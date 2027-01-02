//! Sidecar bridge: spawns the Python core (`livetrans.app` or frozen `livetrans-core`)
//! and routes newline-delimited JSON-RPC 2.0 over stdin/stdout without any Tauri dependency.
use std::collections::HashMap;
use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{mpsc, Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use serde_json::{json, Value};

const REQUEST_TIMEOUT: Duration = Duration::from_secs(30);
const QUIT_WAIT: Duration = Duration::from_secs(5);
const SHUTDOWN_WAIT: Duration = Duration::from_secs(3);

/// What one line of core stdout means for the bridge.
#[derive(Debug)]
pub enum Routed {
    Response {
        id: u64,
        result: Result<Value, String>,
    },
    Notification {
        method: String,
        params: Value,
    },
    Empty,
    Garbage,
}

/// Notifications forwarded from the core reader thread to the GPUI app loop.
#[derive(Debug, Clone)]
pub enum CoreMessage {
    State(Value),
    Subtitles(Value),
    Event { name: String, payload: Value },
    Exited { code: Option<i32> },
}

/// Parse one NDJSON line: a response resolves a pending id, an object with a
/// `method` is a notification, anything else is ignored garbage.
pub fn route_line(line: &str) -> Routed {
    let line = line.trim();
    if line.is_empty() {
        return Routed::Empty;
    }
    let Ok(value) = serde_json::from_str::<Value>(line) else {
        return Routed::Garbage;
    };
    let Some(object) = value.as_object() else {
        return Routed::Garbage;
    };
    if let Some(method) = object.get("method").and_then(Value::as_str) {
        return Routed::Notification {
            method: method.to_string(),
            params: object.get("params").cloned().unwrap_or(Value::Null),
        };
    }
    if let Some(id) = object.get("id").and_then(Value::as_u64) {
        let result = if let Some(error) = object.get("error") {
            Err(error
                .get("message")
                .and_then(Value::as_str)
                .unwrap_or("core error")
                .to_string())
        } else {
            Ok(object.get("result").cloned().unwrap_or(Value::Null))
        };
        return Routed::Response { id, result };
    }
    Routed::Garbage
}

/// Pending request ids waiting for their synchronous or async response.
#[derive(Default)]
pub struct PendingRequests {
    inner: Mutex<HashMap<u64, mpsc::Sender<Result<Value, String>>>>,
}

impl PendingRequests {
    pub fn register(&self, id: u64) -> mpsc::Receiver<Result<Value, String>> {
        let (tx, rx) = mpsc::channel();
        self.inner.lock().unwrap().insert(id, tx);
        rx
    }

    /// Complete a pending request; false when the id is unknown.
    pub fn resolve(&self, id: u64, result: Result<Value, String>) -> bool {
        match self.inner.lock().unwrap().remove(&id) {
            Some(tx) => {
                let _ = tx.send(result);
                true
            }
            None => false,
        }
    }

    pub fn cancel(&self, id: u64) {
        self.inner.lock().unwrap().remove(&id);
    }

    pub fn fail_all(&self, message: &str) {
        for (_, tx) in self.inner.lock().unwrap().drain() {
            let _ = tx.send(Err(message.to_string()));
        }
    }
}

#[derive(Default)]
struct CoreInner {
    child: Option<Child>,
    stdin: Option<ChildStdin>,
}

/// Running Python core process with thread-safe JSON-RPC calls and push stream.
pub struct Core {
    inner: Mutex<CoreInner>,
    pending: PendingRequests,
    next_id: AtomicU64,
    generation: AtomicU64,
    quitting: AtomicBool,
    last_state: Mutex<Value>,
    notify_tx: mpsc::Sender<CoreMessage>,
}

fn repo_root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .canonicalize()
        .unwrap_or_else(|_| PathBuf::from(env!("CARGO_MANIFEST_DIR")).join(".."))
}

fn bundled_command() -> Result<Command, String> {
    if let Ok(python) = std::env::var("LIVETRANS_CORE_PYTHON") {
        let mut command = Command::new(python);
        command.arg("-m").arg("livetrans.app");
        command.current_dir(repo_root());
        return Ok(command);
    }

    // Check frozen sibling core next to the executable first (release builds).
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            let mut candidates = vec![dir.join("livetrans-core").join("livetrans-core")];
            if let Some(parent) = dir.parent() {
                // macOS .app bundle: Contents/MacOS/<exe> -> Contents/Resources/livetrans-core/
                candidates.push(
                    parent
                        .join("Resources")
                        .join("livetrans-core")
                        .join("livetrans-core"),
                );
            }
            for mut bin in candidates {
                if cfg!(windows) {
                    bin.set_extension("exe");
                }
                if bin.is_file() {
                    return Ok(Command::new(bin));
                }
            }
        }
    }

    // Development fallback: repo .venv Python running `python -m livetrans.app`.
    let root = repo_root();
    #[cfg(windows)]
    let python = root.join(".venv").join("Scripts").join("python.exe");
    #[cfg(not(windows))]
    let python = root.join(".venv").join("bin").join("python");

    if python.is_file() {
        let mut command = Command::new(python);
        command.arg("-m").arg("livetrans.app");
        command.current_dir(&root);
        return Ok(command);
    }

    let mut fallback = Command::new(if cfg!(windows) { "python" } else { "python3" });
    fallback.arg("-m").arg("livetrans.app");
    fallback.current_dir(&root);
    Ok(fallback)
}

fn core_command() -> Result<Command, String> {
    let mut command = bundled_command()?;
    if std::env::var("LIVETRANS_PREVIEW").as_deref() == Ok("1") {
        command.arg("--preview");
    }
    if let Ok(config) = std::env::var("LIVETRANS_CONFIG") {
        command.arg("--config").arg(config);
    }
    command
        .env("PYTHONIOENCODING", "utf-8")
        .env("PYTHONUNBUFFERED", "1")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::inherit());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        command.creation_flags(CREATE_NO_WINDOW);
    }
    Ok(command)
}

impl Core {
    pub fn new() -> (Arc<Self>, mpsc::Receiver<CoreMessage>) {
        let (notify_tx, notify_rx) = mpsc::channel();
        let core = Arc::new(Self {
            inner: Mutex::new(CoreInner::default()),
            pending: PendingRequests::default(),
            next_id: AtomicU64::new(1),
            generation: AtomicU64::new(0),
            quitting: AtomicBool::new(false),
            last_state: Mutex::new(Value::Null),
            notify_tx,
        });
        (core, notify_rx)
    }

    /// Spawn (or respawn) the Python core; idempotent while alive.
    pub fn spawn(self: &Arc<Self>) -> Result<(), String> {
        let mut inner = self.inner.lock().unwrap();
        if let Some(child) = inner.child.as_mut() {
            if child.try_wait().map(|s| s.is_none()).unwrap_or(false) {
                return Ok(());
            }
            let _ = child.kill();
        }
        self.pending.fail_all("核心进程已重启");
        self.quitting.store(false, Ordering::SeqCst);
        let mut child = core_command()
            .and_then(|mut c| c.spawn().map_err(|e| format!("核心进程启动失败: {e}")))?;
        let stdout = child.stdout.take().ok_or("无法读取核心输出")?;
        inner.stdin = child.stdin.take();
        inner.child = Some(child);
        let generation = self.generation.fetch_add(1, Ordering::SeqCst) + 1;
        drop(inner);
        let core = Arc::clone(self);
        thread::Builder::new()
            .name("livetrans-core-reader".into())
            .spawn(move || core.read_lines(generation, stdout))
            .map(|_| ())
            .map_err(|e| e.to_string())
    }

    fn write_line(&self, line: &str) -> Result<(), String> {
        let mut inner = self.inner.lock().unwrap();
        let stdin = inner.stdin.as_mut().ok_or("核心进程未运行")?;
        stdin
            .write_all(line.as_bytes())
            .and_then(|()| stdin.write_all(b"\n"))
            .and_then(|()| stdin.flush())
            .map_err(|e| format!("写入核心失败: {e}"))
    }

    /// Blocking JSON-RPC call intended to run on a background thread.
    pub fn call_blocking(&self, method: &str, params: Option<Value>) -> Result<Value, String> {
        let id = self.next_id.fetch_add(1, Ordering::SeqCst);
        let rx = self.pending.register(id);
        let request = json!({
            "jsonrpc": "2.0",
            "id": id,
            "method": method,
            "params": params.unwrap_or(Value::Null),
        });
        if let Err(err) = self.write_line(&request.to_string()) {
            self.pending.cancel(id);
            return Err(err);
        }
        let result = match rx.recv_timeout(REQUEST_TIMEOUT) {
            Ok(result) => result,
            Err(mpsc::RecvTimeoutError::Timeout) => {
                self.pending.cancel(id);
                Err("核心请求超时".into())
            }
            Err(mpsc::RecvTimeoutError::Disconnected) => Err("核心响应通道已断开".into()),
        };
        if let Some(state) = result
            .as_ref()
            .ok()
            .filter(|_| method == "app.snapshot")
            .and_then(|v| v.get("state"))
        {
            *self.last_state.lock().unwrap() = state.clone();
        }
        result
    }

    /// Fire-and-forget call on a detached background thread (never blocks GPUI render thread).
    pub fn call_detached(self: &Arc<Self>, method: &'static str, params: Option<Value>) {
        let core = Arc::clone(self);
        thread::spawn(move || {
            if let Err(err) = core.call_blocking(method, params) {
                log::warn!("核心调用 {method} 失败: {err}");
            }
        });
    }

    fn read_lines(&self, generation: u64, stdout: ChildStdout) {
        for line in BufReader::new(stdout).lines() {
            match line {
                Ok(line) => self.handle_line(&line),
                Err(error) => {
                    log::warn!("读取核心输出失败: {error}");
                    break;
                }
            }
        }
        self.on_exit(generation);
    }

    fn handle_line(&self, line: &str) {
        match route_line(line) {
            Routed::Empty => {}
            Routed::Garbage => log::warn!("忽略无法解析的核心输出"),
            Routed::Response { id, result } => {
                if !self.pending.resolve(id, result) {
                    log::warn!("忽略未知请求 id {id} 的响应");
                }
            }
            Routed::Notification { method, params } => self.on_notification(&method, params),
        }
    }

    fn on_notification(&self, method: &str, params: Value) {
        match method {
            "state" => {
                *self.last_state.lock().unwrap() = params.clone();
                let _ = self.notify_tx.send(CoreMessage::State(params));
            }
            "subtitles" => {
                let _ = self.notify_tx.send(CoreMessage::Subtitles(params));
            }
            "event" => {
                let name = params
                    .get("name")
                    .and_then(Value::as_str)
                    .unwrap_or_default()
                    .to_string();
                let payload = params.get("payload").cloned().unwrap_or(Value::Null);
                if name == "quitReady" {
                    self.quitting.store(true, Ordering::SeqCst);
                    self.wait_child_exit(QUIT_WAIT);
                }
                let _ = self.notify_tx.send(CoreMessage::Event { name, payload });
            }
            _ => {}
        }
    }

    fn wait_child_exit(&self, budget: Duration) {
        let deadline = Instant::now() + budget;
        loop {
            let exited = {
                let mut inner = self.inner.lock().unwrap();
                match inner.child.as_mut() {
                    Some(child) => child.try_wait().map(|s| s.is_some()).unwrap_or(true),
                    None => true,
                }
            };
            if exited || Instant::now() >= deadline {
                break;
            }
            thread::sleep(Duration::from_millis(50));
        }
    }

    fn on_exit(&self, generation: u64) {
        if generation != self.generation.load(Ordering::SeqCst) {
            return;
        }
        let code = {
            let mut inner = self.inner.lock().unwrap();
            inner.stdin = None;
            inner
                .child
                .as_mut()
                .and_then(|child| child.wait().ok().and_then(|s| s.code()))
        };
        self.pending.fail_all("核心进程已退出");
        if self.quitting.load(Ordering::SeqCst) {
            return;
        }
        let _ = self.notify_tx.send(CoreMessage::Exited { code });
    }

    /// Ask the core to close gracefully, wait briefly, then terminate. Idempotent.
    pub fn shutdown_graceful(&self) {
        self.quitting.store(true, Ordering::SeqCst);
        let running = {
            let mut inner = self.inner.lock().unwrap();
            inner
                .child
                .as_mut()
                .map(|child| child.try_wait().ok().flatten().is_none())
                .unwrap_or(false)
        };
        if !running {
            return;
        }
        let request = json!({
            "jsonrpc": "2.0",
            "id": self.next_id.fetch_add(1, Ordering::SeqCst),
            "method": "app.shutdown",
            "params": {}
        });
        let _ = self.write_line(&request.to_string());
        self.wait_child_exit(SHUTDOWN_WAIT);
        let mut inner = self.inner.lock().unwrap();
        if let Some(child) = inner.child.as_mut() {
            if child.try_wait().ok().flatten().is_none() {
                let _ = child.kill();
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn response_resolves_pending_id() {
        let pending = PendingRequests::default();
        let rx = pending.register(7);
        match route_line(r#"{"jsonrpc":"2.0","id":7,"result":{"ok":true}}"#) {
            Routed::Response { id, result } => assert!(pending.resolve(id, result)),
            _ => panic!("expected response"),
        }
        assert_eq!(rx.try_recv().unwrap().unwrap()["ok"], true);
    }

    #[test]
    fn error_response_becomes_err() {
        let pending = PendingRequests::default();
        let rx = pending.register(3);
        match route_line(
            r#"{"jsonrpc":"2.0","id":3,"error":{"code":-32601,"message":"Method not found"}}"#,
        ) {
            Routed::Response { id, result } => assert!(pending.resolve(id, result)),
            _ => panic!("expected response"),
        }
        assert_eq!(rx.try_recv().unwrap().unwrap_err(), "Method not found");
    }

    #[test]
    fn notifications_are_routed() {
        match route_line(r#"{"jsonrpc":"2.0","method":"subtitles","params":{"entries":[]}}"#) {
            Routed::Notification { method, params } => {
                assert_eq!(method, "subtitles");
                assert_eq!(params["entries"], json!([]));
            }
            _ => panic!("expected notification"),
        }
    }

    #[test]
    fn garbage_and_blank_lines_are_ignored() {
        assert!(matches!(route_line("not json {"), Routed::Garbage));
        assert!(matches!(route_line("   "), Routed::Empty));
        assert!(matches!(route_line(r#"["a","b"]"#), Routed::Garbage));
        assert!(matches!(
            route_line(r#"{"jsonrpc":"2.0"}"#),
            Routed::Garbage
        ));
    }

    #[test]
    fn null_id_response_is_ignored() {
        assert!(matches!(
            route_line(
                r#"{"jsonrpc":"2.0","id":null,"error":{"code":-32700,"message":"Parse error"}}"#
            ),
            Routed::Garbage
        ));
    }

    #[test]
    fn live_python_core_preview_roundtrip() {
        // Spawns the real Python core in preview mode (zero audio/model/network access)
        // and verifies NDJSON-RPC snapshot + setting mutation + graceful shutdown.
        let root = repo_root();
        #[cfg(windows)]
        let venv_python = root.join(".venv").join("Scripts").join("python.exe");
        #[cfg(not(windows))]
        let venv_python = root.join(".venv").join("bin").join("python");
        if !venv_python.is_file() {
            return;
        }
        let tmp_cfg = std::env::temp_dir().join(format!(
            "livetrans-gpui-test-{}.json",
            std::process::id()
        ));
        let (core, _rx) = Core::new();
        let mut cmd = Command::new(&venv_python);
        cmd.arg("-m")
            .arg("livetrans.app")
            .arg("--preview")
            .arg("--config")
            .arg(&tmp_cfg)
            .current_dir(&root)
            .env("PYTHONIOENCODING", "utf-8")
            .env("PYTHONUNBUFFERED", "1")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        let mut child = cmd.spawn().expect("spawn preview python core");
        let stdout = child.stdout.take().expect("stdout");
        {
            let mut inner = core.inner.lock().unwrap();
            inner.stdin = child.stdin.take();
            inner.child = Some(child);
        }
        let generation = core.generation.fetch_add(1, Ordering::SeqCst) + 1;
        let reader_core = Arc::clone(&core);
        thread::spawn(move || reader_core.read_lines(generation, stdout));

        let snap = core
            .call_blocking("app.snapshot", None)
            .expect("app.snapshot succeeds");
        let state: crate::state::CoreState =
            serde_json::from_value(snap["state"].clone()).expect("CoreState parses");
        assert_eq!(state.app.state, "idle");
        assert!(!state.settings.target_languages.is_empty());

        let _ = core
            .call_blocking(
                "settings.set",
                Some(json!({ "path": "asr.language", "value": "ja" })),
            )
            .expect("settings.set succeeds");

        core.shutdown_graceful();
        let _ = std::fs::remove_file(&tmp_cfg);
    }
}
