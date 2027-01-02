//! LiveTrans native GPU-accelerated desktop application powered by GPUI.
//!
//! Spawns the standalone Python core (`livetrans.app` / frozen `livetrans-core`)
//! over stdin/stdout NDJSON-RPC, renders the 7-page Control Center plus a
//! transparent always-on-top Subtitle Overlay window, and syncs the OS tray.
mod app_view;
mod assets;
mod components;
mod core;
mod overlay_view;
mod pages;
mod platform;
mod state;
mod store;
mod theme;

use std::cell::RefCell;
use std::rc::Rc;
use std::sync::Arc;
use std::thread;

use gpui::{
    point, px, size, App, AppContext, Bounds, SharedString, TitlebarOptions,
    WindowBackgroundAppearance, WindowBounds, WindowDecorations, WindowHandle, WindowKind,
    WindowOptions,
};

use crate::app_view::ControlCenter;
use crate::assets::LiveTransAssets;
use crate::core::Core;
use crate::overlay_view::SubtitleOverlay;
use crate::platform::{
    apply_main_window_chrome, apply_subtitle_overlay_style, TrayAction, TrayController,
};
use crate::store::{AppStore, StoreEvent};

#[derive(Default)]
struct WindowRegistry {
    main: Option<WindowHandle<ControlCenter>>,
    overlay: Option<WindowHandle<SubtitleOverlay>>,
    opening_overlay: bool,
}

fn subtitle_window_height(max_lines: usize, font_size: f64, show_original: bool) -> f32 {
    let fs = font_size.clamp(10.0, 48.0) as f32;
    let orig_h = if show_original {
        (fs * 0.72).max(11.5) * 1.45
    } else {
        0.0
    };
    let trans_h = fs * 1.55;
    let per_entry = orig_h + trans_h + if show_original { 6.0 } else { 2.0 };
    let gaps = max_lines.saturating_sub(1) as f32 * 10.0;
    // Symmetric 18px top + 18px bottom padding plus safety cushion for multi-script ascenders.
    (max_lines.clamp(1, 10) as f32 * per_entry + gaps + 46.0).clamp(112.0, 520.0)
}

fn subtitle_window_options(
    width: f64,
    height: f32,
    opacity: f64,
    cx: &App,
) -> WindowOptions {
    let w = width.clamp(300.0, 2400.0) as f32;
    let h = height;
    let bounds = cx
        .primary_display()
        .map(|display| {
            let vis = display.visible_bounds();
            let clamped_w = px(w).min(vis.size.width - px(32.0)).max(px(300.0));
            let clamped_h = px(h).min(vis.size.height - px(32.0));
            let origin_x = vis.origin.x + (vis.size.width - clamped_w) * 0.5;
            let origin_y = (vis.origin.y + vis.size.height - clamped_h - px(52.0))
                .max(vis.origin.y + px(16.0));
            Bounds::new(point(origin_x, origin_y), size(clamped_w, clamped_h))
        })
        .unwrap_or_else(|| Bounds::centered(None, size(px(w), px(h)), cx));
    WindowOptions {
        window_bounds: Some(WindowBounds::Windowed(bounds)),
        titlebar: None,
        focus: false,
        show: true,
        kind: WindowKind::PopUp,
        is_movable: true,
        is_resizable: false,
        is_minimizable: false,
        window_background: if opacity <= 0.05 {
            WindowBackgroundAppearance::Transparent
        } else {
            WindowBackgroundAppearance::Blurred
        },
        window_decorations: Some(WindowDecorations::Client),
        app_id: Some("livetrans-subtitle".to_string()),
        ..Default::default()
    }
}

fn main() {
    env_logger::Builder::from_env(env_logger::Env::default().default_filter_or("info")).init();

    let (core, notify_rx) = Core::new();
    if let Err(err) = core.spawn() {
        log::error!("核心进程启动失败: {err}");
    }

    // Bridge blocking mpsc receiver into an async smol channel so GPUI wakes immediately with 0% idle CPU.
    let (async_tx, async_rx) = smol::channel::unbounded();
    thread::Builder::new()
        .name("livetrans-core-bridge".into())
        .spawn(move || {
            while let Ok(msg) = notify_rx.recv() {
                if async_tx.send_blocking(msg).is_err() {
                    break;
                }
            }
        })
        .ok();

    // Bridge OS tray menu actions into GPUI's foreground event loop.
    let (tray_tx, tray_rx) = smol::channel::unbounded();
    let tray = TrayController::build(move |action| {
        let _ = tray_tx.send_blocking(action);
    })
    .map(Arc::new);

    let core_for_run = Arc::clone(&core);
    let core_for_exit = Arc::clone(&core);

    gpui_platform::application()
        .with_assets(LiveTransAssets)
        .run(move |cx: &mut App| {
            let store = cx.new(|_| AppStore::new(Arc::clone(&core_for_run)));
            let windows = Rc::new(RefCell::new(WindowRegistry::default()));

            let main_bounds = Bounds::centered(None, size(px(1120.0), px(740.0)), cx);
            let custom_titlebar = cfg!(any(target_os = "windows", target_os = "macos"));
            let main_options = WindowOptions {
                window_bounds: Some(WindowBounds::Windowed(main_bounds)),
                titlebar: Some(TitlebarOptions {
                    title: Some(SharedString::from("LiveTrans")),
                    appears_transparent: custom_titlebar,
                    traffic_light_position: if cfg!(target_os = "macos") {
                        Some(point(px(14.0), px(12.0)))
                    } else {
                        None
                    },
                }),
                focus: true,
                show: true,
                kind: WindowKind::Normal,
                is_movable: true,
                is_resizable: true,
                is_minimizable: true,
                window_min_size: Some(size(px(840.0), px(560.0))),
                app_id: Some("livetrans".to_string()),
                ..Default::default()
            };

            let store_for_main = store.clone();
            let core_for_close = Arc::clone(&core_for_run);
            let windows_for_main = Rc::clone(&windows);
            let open_main = cx.open_window(main_options, move |window, cx| {
                apply_main_window_chrome(window);
                let core_close = Arc::clone(&core_for_close);
                window.on_window_should_close(cx, move |_window, _cx| {
                    core_close.call_detached("app.requestQuit", None);
                    false
                });
                cx.new(|cx| {
                    let view = ControlCenter::new(store_for_main, cx);
                    view.focus_root(window, cx);
                    view
                })
            });
            cx.spawn(async move |_cx| {
                if let Ok(handle) = open_main.await {
                    windows_for_main.borrow_mut().main = Some(handle);
                } else {
                    log::error!("无法打开 LiveTrans 控制中心窗口");
                }
            })
            .detach();

            // React to shell-level store events (overlay lifecycle, tray sync, focus, quit).
            let windows_sub = Rc::clone(&windows);
            let tray_sub = tray.clone();
            let store_for_sub = store.clone();
            let core_for_quit = Arc::clone(&core_for_run);
            cx.subscribe(&store, move |_emitter, event: &StoreEvent, cx: &mut App| {
                match event {
                    StoreEvent::ShowControlCenter => {
                        if let Some(handle) = windows_sub.borrow().main {
                            let _ = handle.update(cx, |_view, window, _cx| {
                                window.activate_window();
                            });
                        }
                    }
                    StoreEvent::SyncShell {
                        state,
                        busy,
                        subtitle_visible,
                        click_through,
                        subtitle_opacity,
                        subtitle_width,
                        subtitle_font_size,
                        subtitle_max_lines,
                        subtitle_show_original,
                    } => {
                        if let Some(t) = &tray_sub {
                            t.sync(state, *busy, *subtitle_visible, *click_through);
                        }
                        let existing = windows_sub.borrow().overlay;
                        let opening = windows_sub.borrow().opening_overlay;
                        let target_h = subtitle_window_height(
                            *subtitle_max_lines,
                            *subtitle_font_size,
                            *subtitle_show_original,
                        );
                        if *subtitle_visible {
                            if let Some(handle) = existing {
                                let w = subtitle_width.clamp(300.0, 2400.0) as f32;
                                let _ = handle.update(cx, |_view, window, _cx| {
                                    apply_subtitle_overlay_style(
                                        window,
                                        *click_through,
                                        *subtitle_opacity > 0.05,
                                    );
                                    window.resize(size(px(w), px(target_h)));
                                });
                            } else if !opening {
                                windows_sub.borrow_mut().opening_overlay = true;
                                let opts = subtitle_window_options(
                                    *subtitle_width,
                                    target_h,
                                    *subtitle_opacity,
                                    cx,
                                );
                                let ct = *click_through;
                                let op = *subtitle_opacity;
                                let store_ov = store_for_sub.clone();
                                let win_reg = Rc::clone(&windows_sub);
                                let task = cx.open_window(opts, move |window, cx| {
                                    apply_subtitle_overlay_style(window, ct, op > 0.05);
                                    cx.new(|cx| SubtitleOverlay::new(store_ov, cx))
                                });
                                cx.spawn(async move |_cx| {
                                    let res = task.await;
                                    let mut reg = win_reg.borrow_mut();
                                    reg.opening_overlay = false;
                                    if let Ok(handle) = res {
                                        reg.overlay = Some(handle);
                                    }
                                })
                                .detach();
                            }
                        } else if let Some(handle) = windows_sub.borrow_mut().overlay.take() {
                            let _ = handle.update(cx, |_view, window, _cx| {
                                window.remove_window();
                            });
                        }
                    }
                    StoreEvent::QuitReady => {
                        core_for_quit.shutdown_graceful();
                        cx.quit();
                    }
                    _ => {}
                }
            })
            .detach();

            // Pump core notifications into AppStore on GPUI's foreground executor.
            let store_pump = store.clone();
            cx.spawn(async move |cx| {
                while let Ok(msg) = async_rx.recv().await {
                    let _ = cx.update(|cx| {
                        store_pump.update(cx, |s, cx| s.apply_message(msg, cx));
                    });
                }
            })
            .detach();

            // Pump system tray menu actions into the core / control center.
            let core_tray = Arc::clone(&core_for_run);
            let windows_tray = Rc::clone(&windows);
            cx.spawn(async move |cx| {
                while let Ok(action) = tray_rx.recv().await {
                    match action {
                        TrayAction::OpenControlCenter => {
                            let _ = cx.update(|cx| {
                                if let Some(handle) = windows_tray.borrow().main {
                                    let _ = handle.update(cx, |_v, w, _cx| w.activate_window());
                                }
                            });
                        }
                        TrayAction::TogglePause => core_tray.call_detached("app.togglePause", None),
                        TrayAction::Stop => core_tray.call_detached("app.stop", None),
                        TrayAction::ToggleSubtitles => {
                            core_tray.call_detached("app.toggleSubtitles", None)
                        }
                        TrayAction::ToggleClickThrough => {
                            core_tray.call_detached("app.toggleClickThrough", None)
                        }
                        TrayAction::Quit => core_tray.call_detached("app.requestQuit", None),
                    }
                }
            })
            .detach();

            // Initial startup + snapshot sync with the Python core.
            let core_boot = Arc::clone(&core_for_run);
            let store_boot = store.clone();
            cx.spawn(async move |cx| {
                let snap = smol::unblock(move || {
                    let _ = core_boot.call_blocking("app.startup", None);
                    core_boot.call_blocking("app.snapshot", None)
                })
                .await;
                if let Ok(val) = snap {
                    let _ = cx.update(|cx| {
                        store_boot.update(cx, |s, cx| s.apply_snapshot(val, cx));
                    });
                }
            })
            .detach();
        });

    core_for_exit.shutdown_graceful();
}
