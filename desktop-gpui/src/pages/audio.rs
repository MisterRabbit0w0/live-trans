//! Page 1 — Audio source: segmented System/App scope with hairline radio selector list.
use gpui::{div, prelude::*, px, rgba, Context, FontWeight, Window};
use serde_json::json;

use crate::app_view::ControlCenter;
use crate::components::icons::icon;
use crate::components::widgets::{
    button_with_icon, field_row, hairline, page_header, radio_dot, section_heading,
    segmented_control, setting_row, surface_group, ButtonVariant,
};
use crate::state::read_string;
use crate::theme::Palette;

pub fn render(
    view: &mut ControlCenter,
    palette: Palette,
    window: &mut Window,
    cx: &mut Context<ControlCenter>,
) -> impl IntoElement {
    let (
        mode,
        device,
        process_name,
        devices,
        processes,
        discovery_error,
        refreshing,
        dev_err,
        proc_err,
    ) = {
        let store = view.store.read(cx);
        let draft = &store.state.settings.draft;
        let errors = &store.state.settings.errors;
        let app = &store.state.app;

        let mode = {
            let m = read_string(draft, "audio_source_mode");
            if m.is_empty() {
                "system".to_string()
            } else {
                m
            }
        };
        let device = read_string(draft, "audio_device");
        let process_name = read_string(draft, "audio_process_name");
        let devices: Vec<(String, String)> = if app.devices.is_empty() {
            vec![("默认输出设备".into(), String::new())]
        } else {
            app.devices
                .iter()
                .map(|c| (c.label.clone(), c.value.clone()))
                .collect()
        };
        let processes: Vec<(String, String)> = app
            .processes
            .iter()
            .map(|c| (c.label.clone(), c.value.clone()))
            .collect();
        (
            mode,
            device,
            process_name,
            devices,
            processes,
            app.discovery_error.clone(),
            app.refreshing,
            errors.get("audio_device").cloned(),
            errors.get("audio_process_name").cloned(),
        )
    };

    view.audio_process_input
        .update(cx, |inp, cx| inp.sync_external(&process_name, window, cx));

    let s_mode = view.store.clone();
    let scope_group = surface_group(palette).child(setting_row(
        "捕获范围",
        None,
        palette,
        segmented_control(
            "audio-mode",
            &[("整个系统", "system"), ("指定软件", "process")],
            &mode,
            palette,
            move |val, _w, cx| {
                s_mode.update(cx, |s, cx| {
                    s.set_setting("audio_source_mode", json!(val), cx);
                });
            },
        ),
    ));

    let mut target_group = surface_group(palette);
    if mode == "system" {
        let last_idx = devices.len().saturating_sub(1);
        for (idx, (label, val)) in devices.iter().enumerate() {
            if idx > 0 {
                target_group = target_group.child(hairline(palette));
            }
            let selected = *val == device;
            let val_s = val.clone();
            let s_dev = view.store.clone();
            let mut row = div()
                .id(("audio-dev-row", idx))
                .flex()
                .items_center()
                .justify_between()
                .gap_3()
                .min_h(px(42.0))
                .px_4()
                .py_2()
                .bg(if selected {
                    palette.accent_soft
                } else {
                    rgba(0x00000000)
                });
            if idx == 0 {
                row = row.rounded_t(px(9.0));
            }
            if idx == last_idx && dev_err.is_none() {
                row = row.rounded_b(px(9.0));
            }
            target_group = target_group.child(
                row
                    .hover(move |s| {
                        if selected {
                            s
                        } else {
                            s.bg(palette.surface_alt)
                        }
                    })
                    .on_click(move |_ev, _w, cx| {
                        s_dev.update(cx, |s, cx| {
                            s.set_setting("audio_device", json!(val_s.clone()), cx);
                        });
                    })
                    .child(
                        div()
                            .flex()
                            .items_center()
                            .gap_2p5()
                            .child(radio_dot(selected, palette))
                            .child(
                                div()
                                    .text_size(px(13.0))
                                    .font_weight(if selected {
                                        FontWeight::MEDIUM
                                    } else {
                                        FontWeight::NORMAL
                                    })
                                    .text_color(palette.text)
                                    .child(label.clone()),
                            ),
                    ),
            );
        }
        if let Some(err) = dev_err {
            target_group = target_group
                .child(hairline(palette))
                .child(div().px_4().py_2().text_size(px(12.0)).text_color(palette.danger).child(err));
        }
    } else {
        if !processes.is_empty() {
            for (idx, (label, val)) in processes.iter().enumerate() {
                if idx > 0 {
                    target_group = target_group.child(hairline(palette));
                }
                let selected = *val == process_name;
                let val_s = val.clone();
                let s_proc = view.store.clone();
                let mut row = div()
                    .id(("audio-proc-row", idx))
                    .flex()
                    .items_center()
                    .justify_between()
                    .gap_3()
                    .min_h(px(40.0))
                    .px_4()
                    .py_2()
                    .bg(if selected {
                        palette.accent_soft
                    } else {
                        rgba(0x00000000)
                    });
                if idx == 0 {
                    row = row.rounded_t(px(9.0));
                }
                target_group = target_group.child(
                    row
                        .hover(move |s| {
                            if selected {
                                s
                            } else {
                                s.bg(palette.surface_alt)
                            }
                        })
                        .on_click(move |_ev, _w, cx| {
                            s_proc.update(cx, |s, cx| {
                                s.set_setting("audio_process_name", json!(val_s.clone()), cx);
                            });
                        })
                        .child(
                            div()
                                .flex()
                                .items_center()
                                .gap_2p5()
                                .child(radio_dot(selected, palette))
                                .child(
                                    div()
                                        .text_size(px(13.0))
                                        .font_weight(if selected {
                                            FontWeight::MEDIUM
                                        } else {
                                            FontWeight::NORMAL
                                        })
                                        .text_color(palette.text)
                                        .child(label.clone()),
                                ),
                        ),
                );
            }
            target_group = target_group.child(hairline(palette));
        }
        let proc_input_view = view.audio_process_input.update(cx, |inp, cx| {
            inp.render_styled(palette, window, cx).into_any_element()
        });
        target_group = target_group.child(field_row(
            "手动输入进程名",
            Some("如 chrome.exe"),
            proc_err.as_deref(),
            palette,
            proc_input_view,
        ));
    }

    let mut page = div()
        .flex()
        .flex_col()
        .gap_3()
        .child(
            page_header("声音来源", palette).child(button_with_icon(
                "audio-refresh",
                "refresh",
                if refreshing { "刷新中…" } else { "刷新设备" },
                ButtonVariant::Secondary,
                refreshing,
                palette,
                cx.listener(|this, _ev, _w, cx| {
                    this.store.read(cx).call("app.refreshDevices", None);
                }),
            )),
        )
        .child(scope_group)
        .child(section_heading(
            if mode == "system" {
                "音频输出设备"
            } else {
                "运行中的应用"
            },
            palette,
        ))
        .child(target_group);

    if !discovery_error.is_empty() {
        let mode_msg = if mode == "system" {
            let parts: Vec<&str> = discovery_error
                .split('；')
                .map(str::trim)
                .filter(|s| !s.is_empty() && !s.contains("软件列表") && !s.contains("进程名"))
                .collect();
            if parts.is_empty() {
                "无法枚举系统输出设备，当前仍可使用「默认输出设备」捕获。".to_string()
            } else {
                format!("{}，当前仍可使用「默认输出设备」捕获。", parts.join("；"))
            }
        } else {
            let parts: Vec<&str> = discovery_error
                .split('；')
                .map(str::trim)
                .filter(|s| !s.is_empty() && !s.contains("输出设备"))
                .collect();
            if parts.is_empty() {
                discovery_error.clone()
            } else {
                parts.join("；")
            }
        };
        page = page.child(
            div()
                .flex()
                .items_center()
                .justify_between()
                .gap_3()
                .px_3p5()
                .py_2p5()
                .rounded(px(8.0))
                .bg(palette.danger_soft)
                .border_1()
                .border_color(palette.danger)
                .child(
                    div()
                        .flex_1()
                        .min_w(px(0.0))
                        .flex()
                        .items_center()
                        .gap_2()
                        .child(icon("alert", 14.0, palette.danger))
                        .child(
                            div()
                                .flex_1()
                                .min_w(px(0.0))
                                .text_size(px(12.5))
                                .text_color(palette.danger)
                                .child(mode_msg),
                        ),
                )
                .child(button_with_icon(
                    "audio-err-retry",
                    "refresh",
                    "重试",
                    ButtonVariant::Secondary,
                    refreshing,
                    palette,
                    cx.listener(|this, _ev, _w, cx| {
                        this.store.read(cx).call("app.refreshDevices", None);
                    }),
                )),
        );
    }

    page
}
