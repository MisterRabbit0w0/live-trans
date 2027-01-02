//! Page 1 — Audio source: capture system loopback or a single target application.
use gpui::{div, prelude::*, Context, Window};
use serde_json::json;

use crate::app_view::ControlCenter;
use crate::components::widgets::{
    button, card, field_block, option_chips, page_heading, ButtonVariant,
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
        system_hint,
        app_hint,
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
            app.audio_hints.system.clone(),
            app.audio_hints.app.clone(),
            app.discovery_error.clone(),
            app.refreshing,
            errors.get("audio_device").cloned(),
            errors.get("audio_process_name").cloned(),
        )
    };

    view.audio_process_input
        .update(cx, |inp, cx| inp.sync_external(&process_name, window, cx));

    let source_options = vec![
        ("整个系统".to_string(), "system".to_string()),
        ("指定软件".to_string(), "process".to_string()),
    ];

    let store_handle = view.store.clone();
    let store_dev = view.store.clone();
    let store_proc = view.store.clone();

    let mut panel = card(palette).child(field_block(
        "捕获范围",
        None,
        None,
        palette,
        option_chips(
            "audio-mode",
            &source_options,
            &mode,
            palette,
            move |val, _w, cx| {
                store_handle.update(cx, |s, cx| {
                    s.set_setting("audio_source_mode", json!(val), cx);
                });
            },
        ),
    ));

    if mode == "system" {
        panel = panel.child(field_block(
            "输出设备",
            Some(&system_hint),
            dev_err.as_deref(),
            palette,
            option_chips(
                "audio-dev",
                &devices,
                &device,
                palette,
                move |val, _w, cx| {
                    store_dev.update(cx, |s, cx| {
                        s.set_setting("audio_device", json!(val), cx);
                    });
                },
            ),
        ));
    } else {
        let mut proc_col = div().flex().flex_col().gap_2();
        if !processes.is_empty() {
            proc_col = proc_col.child(option_chips(
                "audio-proc-chip",
                &processes,
                &process_name,
                palette,
                move |val, _w, cx| {
                    store_proc.update(cx, |s, cx| {
                        s.set_setting("audio_process_name", json!(val), cx);
                    });
                },
            ));
        }
        let proc_input_view = view.audio_process_input.update(cx, |inp, cx| {
            inp.render_styled(palette, window, cx).into_any_element()
        });
        proc_col = proc_col.child(proc_input_view);
        panel = panel.child(field_block(
            "目标软件",
            Some(&app_hint),
            proc_err.as_deref(),
            palette,
            proc_col,
        ));
    }

    panel = panel.child(
        div()
            .flex()
            .items_center()
            .justify_between()
            .gap_3()
            .pt_1()
            .child(
                div()
                    .flex_1()
                    .text_xs()
                    .text_color(if discovery_error.is_empty() {
                        palette.text_muted
                    } else {
                        palette.danger
                    })
                    .child(if discovery_error.is_empty() {
                        "设备变更后，刷新列表并重新选择。".to_string()
                    } else {
                        discovery_error
                    }),
            )
            .child(button(
                "audio-refresh",
                if refreshing { "正在刷新…" } else { "刷新列表" },
                ButtonVariant::Secondary,
                refreshing,
                palette,
                cx.listener(|this, _ev, _w, cx| {
                    this.store.read(cx).call("app.refreshDevices", None);
                }),
            )),
    );

    div()
        .flex()
        .flex_col()
        .gap_4()
        .child(page_heading(
            "声音来源",
            Some("捕获系统声音，或指定一个应用。"),
            palette,
        ))
        .child(panel)
        .child(
            div()
                .text_xs()
                .text_color(palette.text_subtle)
                .child("声音来源的修改将在应用设置后生效。"),
        )
}
