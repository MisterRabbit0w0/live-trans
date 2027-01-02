//! Native window helpers (always-on-top transparent click-through subtitle overlay,
//! DWM rounded corners) and optional system tray integration for Windows & macOS.
use gpui::{Window, WindowBackgroundAppearance};

/// Configure the floating subtitle window's native OS flags (always-on-top,
/// no-taskbar/all-spaces, and dynamic click-through cursor transparency).
pub fn apply_subtitle_overlay_style(window: &Window, click_through: bool, opaque_backdrop: bool) {
    window.set_background_appearance(if opaque_backdrop {
        WindowBackgroundAppearance::Blurred
    } else {
        WindowBackgroundAppearance::Transparent
    });
    apply_platform_overlay_flags(window, click_through);
}

#[cfg(target_os = "windows")]
fn apply_platform_overlay_flags(window: &Window, click_through: bool) {
    use raw_window_handle::{HasWindowHandle, RawWindowHandle};
    use windows::Win32::Foundation::HWND;
    use windows::Win32::UI::WindowsAndMessaging::{
        GetWindowLongPtrW, SetWindowLongPtrW, SetWindowPos, GWL_EXSTYLE, HWND_TOPMOST,
        SWP_FRAMECHANGED, SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE, WS_EX_LAYERED, WS_EX_NOACTIVATE,
        WS_EX_TOOLWINDOW, WS_EX_TOPMOST, WS_EX_TRANSPARENT,
    };

    let Ok(handle) = HasWindowHandle::window_handle(window) else {
        return;
    };
    let RawWindowHandle::Win32(win32) = handle.as_raw() else {
        return;
    };
    let hwnd = HWND(win32.hwnd.get() as *mut std::ffi::c_void);
    unsafe {
        let mut ex = GetWindowLongPtrW(hwnd, GWL_EXSTYLE) as u32;
        ex |= WS_EX_TOPMOST.0 | WS_EX_TOOLWINDOW.0 | WS_EX_NOACTIVATE.0;
        if click_through {
            ex |= WS_EX_LAYERED.0 | WS_EX_TRANSPARENT.0;
        } else {
            ex &= !(WS_EX_TRANSPARENT.0 | WS_EX_LAYERED.0);
        }
        let _ = SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex as isize);
        let _ = SetWindowPos(
            hwnd,
            Some(HWND_TOPMOST),
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        );
    }
}

#[cfg(target_os = "macos")]
fn apply_platform_overlay_flags(window: &Window, click_through: bool) {
    use objc2::msg_send;
    use objc2::runtime::AnyObject;
    use raw_window_handle::{HasWindowHandle, RawWindowHandle};

    let Ok(handle) = HasWindowHandle::window_handle(window) else {
        return;
    };
    let RawWindowHandle::AppKit(appkit) = handle.as_raw() else {
        return;
    };
    unsafe {
        let ns_view = appkit.ns_view.as_ptr() as *mut AnyObject;
        if ns_view.is_null() {
            return;
        }
        let ns_window: *mut AnyObject = msg_send![ns_view, window];
        if ns_window.is_null() {
            return;
        }
        // NSFloatingWindowLevel = 3; CanJoinAllSpaces (1<<0) | Stationary (1<<4) | FullScreenAuxiliary (1<<8)
        let floating_level: isize = 3;
        let behavior: usize = (1 << 0) | (1 << 4) | (1 << 8);
        let _: () = msg_send![ns_window, setLevel: floating_level];
        let _: () = msg_send![ns_window, setCollectionBehavior: behavior];
        let _: () = msg_send![ns_window, setIgnoresMouseEvents: click_through];
        let _: () = msg_send![ns_window, setHasShadow: false];
    }
}

#[cfg(not(any(target_os = "windows", target_os = "macos")))]
fn apply_platform_overlay_flags(_window: &Window, _click_through: bool) {
    // On Linux, GPUI's `WindowKind::PopUp` + `WindowBackgroundAppearance::Transparent`
    // provide the floating transparent surface without requiring platform FFI.
}

/// Apply native rounded corners to the control center window on Windows 11.
#[cfg(target_os = "windows")]
pub fn apply_main_window_chrome(window: &Window) {
    use raw_window_handle::{HasWindowHandle, RawWindowHandle};
    use windows::Win32::Foundation::HWND;
    use windows::Win32::Graphics::Dwm::{
        DwmSetWindowAttribute, DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND,
    };

    if let Ok(handle) = HasWindowHandle::window_handle(window) {
        if let RawWindowHandle::Win32(win32) = handle.as_raw() {
            let hwnd = HWND(win32.hwnd.get() as *mut std::ffi::c_void);
            let pref = DWMWCP_ROUND;
            unsafe {
                let _ = DwmSetWindowAttribute(
                    hwnd,
                    DWMWA_WINDOW_CORNER_PREFERENCE,
                    &pref as *const _ as *const _,
                    std::mem::size_of_val(&pref) as u32,
                );
            }
        }
    }
}

#[cfg(not(target_os = "windows"))]
pub fn apply_main_window_chrome(_window: &Window) {}

/// Actions emitted from the OS system tray menu.
#[allow(dead_code)]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TrayAction {
    OpenControlCenter,
    TogglePause,
    Stop,
    ToggleSubtitles,
    ToggleClickThrough,
    Quit,
}

#[cfg(any(target_os = "windows", target_os = "macos"))]
pub struct TrayController {
    _tray: tray_icon::TrayIcon,
    pause: tray_icon::menu::MenuItem,
    stop: tray_icon::menu::MenuItem,
    subtitles: tray_icon::menu::MenuItem,
    click_through: tray_icon::menu::MenuItem,
}

#[cfg(any(target_os = "windows", target_os = "macos"))]
impl TrayController {
    pub fn build(on_action: impl Fn(TrayAction) + Send + Sync + 'static) -> Option<Self> {
        use std::sync::Arc;
        use tray_icon::menu::{Menu, MenuEvent, MenuItem, PredefinedMenuItem};
        use tray_icon::{Icon, MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};

        let open = MenuItem::with_id("open", "打开控制中心", true, None);
        let pause = MenuItem::with_id("pause", "开始翻译", true, None);
        let stop = MenuItem::with_id("stop", "停止翻译", false, None);
        let subtitles = MenuItem::with_id("subtitles", "显示字幕", true, None);
        let click_through = MenuItem::with_id("click_through", "锁定字幕穿透", true, None);
        let quit = MenuItem::with_id("quit", "退出 LiveTrans", true, None);

        let menu = Menu::new();
        let _ = menu.append_items(&[
            &open,
            &PredefinedMenuItem::separator(),
            &pause,
            &stop,
            &subtitles,
            &click_through,
            &PredefinedMenuItem::separator(),
            &quit,
        ]);

        // Generate a crisp 16x16 brand blue square icon without external asset I/O.
        let mut rgba = vec![0u8; 16 * 16 * 4];
        for y in 0..16usize {
            for x in 0..16usize {
                let idx = (y * 16 + x) * 4;
                let border = x < 2 || x > 13 || y < 2 || y > 13;
                rgba[idx] = if border { 0x17 } else { 0x3b };
                rgba[idx + 1] = if border { 0x67 } else { 0x82 };
                rgba[idx + 2] = if border { 0xdb } else { 0xf6 };
                rgba[idx + 3] = 0xff;
            }
        }
        let icon = Icon::from_rgba(rgba, 16, 16).ok()?;
        let tray = TrayIconBuilder::new()
            .with_tooltip("LiveTrans")
            .with_menu(Box::new(menu))
            .with_icon(icon)
            .build()
            .ok()?;

        let cb = Arc::new(on_action);
        let cb_menu = Arc::clone(&cb);
        MenuEvent::set_event_handler(Some(Arc::new(move |event: MenuEvent| {
            let action = match event.id.0.as_str() {
                "open" => Some(TrayAction::OpenControlCenter),
                "pause" => Some(TrayAction::TogglePause),
                "stop" => Some(TrayAction::Stop),
                "subtitles" => Some(TrayAction::ToggleSubtitles),
                "click_through" => Some(TrayAction::ToggleClickThrough),
                "quit" => Some(TrayAction::Quit),
                _ => None,
            };
            if let Some(a) = action {
                cb_menu(a);
            }
        })));
        TrayIconEvent::set_event_handler(Some(move |event: TrayIconEvent| {
            if matches!(
                event,
                TrayIconEvent::Click {
                    button: MouseButton::Left,
                    button_state: MouseButtonState::Up,
                    ..
                }
            ) {
                cb(TrayAction::OpenControlCenter);
            }
        }));

        Some(Self {
            _tray: tray,
            pause,
            stop,
            subtitles,
            click_through,
        })
    }

    pub fn sync(
        &self,
        state: &str,
        busy: bool,
        subtitle_visible: bool,
        click_through: bool,
    ) {
        let pause_label = match state {
            "running" => "暂停翻译",
            "paused" => "继续翻译",
            _ => "开始翻译",
        };
        self.pause.set_text(pause_label);
        self.pause.set_enabled(!busy);
        self.stop.set_enabled(matches!(
            state,
            "starting" | "running" | "paused" | "error"
        ));
        self.subtitles.set_text(if subtitle_visible {
            "隐藏字幕"
        } else {
            "显示字幕"
        });
        self.click_through.set_text(if click_through {
            "解锁字幕拖动（已穿透）"
        } else {
            "锁定字幕穿透"
        });
    }
}

#[cfg(not(any(target_os = "windows", target_os = "macos")))]
pub struct TrayController;

#[cfg(not(any(target_os = "windows", target_os = "macos")))]
impl TrayController {
    pub fn build(_on_action: impl Fn(TrayAction) + Send + Sync + 'static) -> Option<Self> {
        Some(Self)
    }

    pub fn sync(&self, _state: &str, _busy: bool, _subtitle_visible: bool, _click_through: bool) {}
}
