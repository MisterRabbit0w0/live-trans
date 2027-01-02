//! Reusable LiveTrans GPUI UI primitives: cards, buttons, toggles, option selectors,
//! numeric steppers, progress bars, live audio/VAD meter, subtitle entries, and Markdown.
use gpui::{
    div, prelude::*, px, relative, rgb, rgba, AnyElement, ClickEvent, Div, ElementId, FontWeight,
    SharedString, Window,
};

use crate::theme::Palette;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ButtonVariant {
    Primary,
    Secondary,
    Quiet,
    Danger,
}

pub fn page_heading(
    title: impl Into<SharedString>,
    subtitle: Option<&str>,
    palette: Palette,
) -> Div {
    let mut col = div().flex().flex_col().gap_1().child(
        div()
            .text_xl()
            .font_weight(FontWeight::SEMIBOLD)
            .text_color(palette.text)
            .child(title.into()),
    );
    if let Some(sub) = subtitle {
        if !sub.is_empty() {
            col = col.child(
                div()
                    .text_xs()
                    .text_color(palette.text_muted)
                    .child(sub.to_string()),
            );
        }
    }
    col
}

pub fn card(palette: Palette) -> Div {
    div()
        .flex()
        .flex_col()
        .gap_3()
        .p_4()
        .rounded(px(12.0))
        .bg(palette.surface)
        .border_1()
        .border_color(palette.border)
}

pub fn section_title(title: impl Into<SharedString>, palette: Palette) -> Div {
    div()
        .text_sm()
        .font_weight(FontWeight::SEMIBOLD)
        .text_color(palette.text)
        .child(title.into())
}

pub fn button(
    id: impl Into<ElementId>,
    label: impl Into<SharedString>,
    variant: ButtonVariant,
    disabled: bool,
    palette: Palette,
    on_click: impl Fn(&ClickEvent, &mut Window, &mut gpui::App) + 'static,
) -> AnyElement {
    let (bg, hover_bg, fg, border) = match variant {
        ButtonVariant::Primary => (
            palette.accent,
            palette.accent_hover,
            palette.on_accent,
            palette.accent,
        ),
        ButtonVariant::Secondary => (
            palette.surface_alt,
            palette.surface_hover,
            palette.text,
            palette.border_strong,
        ),
        ButtonVariant::Quiet => (
            rgba(0x00000000),
            palette.surface_hover,
            palette.text_muted,
            rgba(0x00000000),
        ),
        ButtonVariant::Danger => (
            palette.danger,
            palette.danger,
            rgb(0xffffff),
            palette.danger,
        ),
    };

    let mut el = div()
        .id(id)
        .flex()
        .items_center()
        .justify_center()
        .px_3()
        .h(px(32.0))
        .rounded(px(8.0))
        .bg(bg)
        .border_1()
        .border_color(border)
        .text_sm()
        .font_weight(FontWeight::MEDIUM)
        .text_color(fg)
        .child(label.into());

    if disabled {
        el = el.opacity(0.45);
    } else {
        el = el
            .hover(move |s| s.bg(hover_bg))
            .on_click(on_click);
    }
    el.into_any_element()
}

pub fn toggle_row(
    id: impl Into<ElementId>,
    label: impl Into<SharedString>,
    hint: Option<&str>,
    checked: bool,
    palette: Palette,
    on_toggle: impl Fn(bool, &mut Window, &mut gpui::App) + 'static,
) -> AnyElement {
    let track_bg = if checked {
        palette.accent
    } else {
        palette.surface_hover
    };
    let thumb_offset = if checked { px(18.0) } else { px(2.0) };

    let mut text_col = div().flex_1().flex().flex_col().gap_0p5().child(
        div()
            .text_sm()
            .font_weight(FontWeight::MEDIUM)
            .text_color(palette.text)
            .child(label.into()),
    );
    if let Some(h) = hint {
        if !h.is_empty() {
            text_col = text_col.child(
                div()
                    .text_xs()
                    .text_color(palette.text_muted)
                    .child(h.to_string()),
            );
        }
    }

    let next_val = !checked;
    div()
        .id(id)
        .flex()
        .items_center()
        .justify_between()
        .gap_4()
        .py_1()
        .on_click(move |_ev, window, cx| on_toggle(next_val, window, cx))
        .child(text_col)
        .child(
            div()
                .flex()
                .items_center()
                .w(px(38.0))
                .h(px(22.0))
                .rounded(px(11.0))
                .bg(track_bg)
                .border_1()
                .border_color(if checked {
                    palette.accent
                } else {
                    palette.border_strong
                })
                .child(
                    div()
                        .ml(thumb_offset)
                        .w(px(16.0))
                        .h(px(16.0))
                        .rounded(px(8.0))
                        .bg(rgb(0xffffff)),
                ),
        )
        .into_any_element()
}

pub fn field_block(
    label: impl Into<SharedString>,
    hint: Option<&str>,
    error: Option<&str>,
    palette: Palette,
    control: impl IntoElement,
) -> Div {
    let mut col = div().flex().flex_col().gap_1p5().child(
        div()
            .text_sm()
            .font_weight(FontWeight::MEDIUM)
            .text_color(palette.text)
            .child(label.into()),
    );
    col = col.child(control);
    if let Some(err) = error {
        if !err.is_empty() {
            col = col.child(
                div()
                    .text_xs()
                    .text_color(palette.danger)
                    .child(err.to_string()),
            );
        }
    } else if let Some(h) = hint {
        if !h.is_empty() {
            col = col.child(
                div()
                    .text_xs()
                    .text_color(palette.text_muted)
                    .child(h.to_string()),
            );
        }
    }
    col
}

/// Compact selectable chip group for choices (replaces HTML `<select>` with instant 1-click access).
pub fn option_chips(
    id_prefix: &'static str,
    options: &[(String, String)],
    selected: &str,
    palette: Palette,
    on_select: impl Fn(String, &mut Window, &mut gpui::App) + Clone + 'static,
) -> Div {
    let mut row = div().flex().flex_wrap().gap_1p5();
    for (idx, (label, value)) in options.iter().enumerate() {
        let active = value == selected;
        let val_clone = value.clone();
        let cb = on_select.clone();
        row = row.child(
            div()
                .id((id_prefix, idx))
                .px_2p5()
                .py_1()
                .rounded(px(7.0))
                .border_1()
                .text_xs()
                .font_weight(if active {
                    FontWeight::SEMIBOLD
                } else {
                    FontWeight::NORMAL
                })
                .bg(if active {
                    palette.accent_soft
                } else {
                    palette.surface_alt
                })
                .border_color(if active {
                    palette.accent
                } else {
                    palette.border
                })
                .text_color(if active {
                    palette.accent
                } else {
                    palette.text
                })
                .hover(move |s| {
                    if active {
                        s
                    } else {
                        s.bg(palette.surface_hover)
                    }
                })
                .on_click(move |_ev, window, cx| cb(val_clone.clone(), window, cx))
                .child(label.clone()),
        );
    }
    row
}

pub fn number_stepper(
    id_prefix: &'static str,
    label: impl Into<SharedString>,
    display_value: String,
    can_dec: bool,
    can_inc: bool,
    hint: Option<&str>,
    palette: Palette,
    on_dec: impl Fn(&ClickEvent, &mut Window, &mut gpui::App) + 'static,
    on_inc: impl Fn(&ClickEvent, &mut Window, &mut gpui::App) + 'static,
) -> Div {
    let mut col = div().flex().flex_col().gap_1();
    let row = div()
        .flex()
        .items_center()
        .justify_between()
        .gap_3()
        .child(
            div()
                .text_sm()
                .font_weight(FontWeight::MEDIUM)
                .text_color(palette.text)
                .child(label.into()),
        )
        .child(
            div()
                .flex()
                .items_center()
                .gap_1p5()
                .child(button(
                    (id_prefix, 0usize),
                    "−",
                    ButtonVariant::Secondary,
                    !can_dec,
                    palette,
                    on_dec,
                ))
                .child(
                    div()
                        .min_w(px(76.0))
                        .px_2()
                        .py_1()
                        .rounded(px(6.0))
                        .bg(palette.input_bg)
                        .border_1()
                        .border_color(palette.border)
                        .text_sm()
                        .text_color(palette.text)
                        .flex()
                        .justify_center()
                        .child(display_value),
                )
                .child(button(
                    (id_prefix, 1usize),
                    "+",
                    ButtonVariant::Secondary,
                    !can_inc,
                    palette,
                    on_inc,
                )),
        );
    col = col.child(row);
    if let Some(h) = hint {
        if !h.is_empty() {
            col = col.child(
                div()
                    .text_xs()
                    .text_color(palette.text_muted)
                    .child(h.to_string()),
            );
        }
    }
    col
}

pub fn progress_bar(progress: f64, palette: Palette) -> Div {
    let pct = if progress < 0.0 {
        0.35
    } else {
        progress.clamp(0.0, 1.0) as f32
    };
    div()
        .w_full()
        .h(px(6.0))
        .rounded(px(3.0))
        .bg(palette.surface_alt)
        .overflow_hidden()
        .child(
            div()
                .h_full()
                .w(relative(pct))
                .rounded(px(3.0))
                .bg(palette.accent),
        )
}

pub fn status_badge(label: impl Into<SharedString>, tone: &str, palette: Palette) -> Div {
    let (bg, fg) = match tone {
        "success" => (palette.success_soft, palette.success),
        "warning" => (palette.warning_soft, palette.warning),
        "danger" => (palette.danger_soft, palette.danger),
        "accent" => (palette.accent_soft, palette.accent),
        _ => (palette.surface_alt.into(), palette.text_muted),
    };
    div()
        .px_2()
        .py_0p5()
        .rounded(px(999.0))
        .bg(bg)
        .text_xs()
        .font_weight(FontWeight::MEDIUM)
        .text_color(fg)
        .child(label.into())
}

pub fn notice_banner(
    message: &str,
    is_error: bool,
    palette: Palette,
    on_dismiss: Option<Box<dyn Fn(&ClickEvent, &mut Window, &mut gpui::App) + 'static>>,
) -> Div {
    let (bg, border, fg) = if is_error {
        (palette.danger_soft, palette.danger, palette.danger)
    } else {
        (palette.accent_soft, palette.accent, palette.text)
    };
    let mut row = div()
        .flex()
        .items_center()
        .justify_between()
        .gap_3()
        .px_3()
        .py_2()
        .rounded(px(8.0))
        .bg(bg)
        .border_1()
        .border_color(border)
        .child(div().flex_1().text_xs().text_color(fg).child(message.to_string()));
    if let Some(cb) = on_dismiss {
        row = row.child(button(
            "notice-dismiss",
            "关闭",
            ButtonVariant::Quiet,
            false,
            palette,
            move |ev, w, cx| cb(ev, w, cx),
        ));
    }
    row
}

pub fn vad_meter(rms_db: f64, in_speech: bool, palette: Palette) -> Div {
    let pct = (((rms_db + 60.0) / 60.0).clamp(0.0, 1.0)) as f32;
    let db_text = if rms_db <= -59.5 {
        "-60 dB".to_string()
    } else {
        format!("{:.0} dB", rms_db)
    };
    let bar_color = if in_speech {
        palette.success
    } else {
        palette.accent
    };
    div()
        .flex()
        .items_center()
        .gap_2()
        .child(
            div()
                .w(px(8.0))
                .h(px(8.0))
                .rounded(px(4.0))
                .bg(if in_speech {
                    palette.success
                } else {
                    palette.text_subtle
                }),
        )
        .child(
            div()
                .w(px(96.0))
                .h(px(6.0))
                .rounded(px(3.0))
                .bg(palette.surface_alt)
                .overflow_hidden()
                .child(div().h_full().w(relative(pct)).bg(bar_color)),
        )
        .child(
            div()
                .text_xs()
                .text_color(palette.text_muted)
                .child(db_text),
        )
}

/// Renders one bilingual subtitle entry (finalized or live draft with committed/unstable split).
pub fn subtitle_entry(
    original: &str,
    translation: &str,
    unstable: &str,
    show_original: bool,
    font_size: f32,
    draft: bool,
    streaming: bool,
    on_dark: bool,
    centered: bool,
    palette: Palette,
) -> Div {
    let mut col = div().flex().flex_col().gap_0p5();
    if centered {
        col = col.items_center();
    }

    let orig_size = (font_size * 0.72).max(11.0);
    let primary_fg = if on_dark { rgb(0xf8fafc) } else { palette.text };
    let secondary_fg = if on_dark {
        rgba(0xdbe4f0cc)
    } else {
        palette.text_muted
    };
    let unstable_fg = if on_dark {
        rgba(0x94a3b8aa)
    } else {
        palette.text_subtle
    };

    let has_trans = !translation.trim().is_empty() && translation.trim() != original.trim();

    if show_original && !original.trim().is_empty() {
        let committed_part = if !unstable.is_empty() && original.ends_with(unstable) {
            original.trim_end_matches(unstable).to_string()
        } else {
            original.to_string()
        };
        let mut orig_line = div()
            .flex()
            .flex_wrap()
            .gap_1()
            .text_size(px(if has_trans { orig_size } else { font_size }))
            .text_color(if has_trans { secondary_fg } else { primary_fg });
        if centered {
            orig_line = orig_line.justify_center();
        }
        if !committed_part.is_empty() {
            orig_line = orig_line.child(committed_part);
        }
        if !unstable.is_empty() {
            orig_line = orig_line.child(div().text_color(unstable_fg).child(unstable.to_string()));
        }
        col = col.child(orig_line);
    }

    if has_trans {
        let suffix = if streaming { " ▍" } else { "" };
        col = col.child(
            div()
                .text_size(px(font_size))
                .font_weight(FontWeight::MEDIUM)
                .text_color(if draft { secondary_fg } else { primary_fg })
                .child(format!("{translation}{suffix}")),
        );
    } else if !show_original && !original.trim().is_empty() {
        col = col.child(
            div()
                .text_size(px(font_size))
                .text_color(if draft { secondary_fg } else { primary_fg })
                .child(original.to_string()),
        );
    }

    if draft {
        col = col.opacity(0.84);
    }
    col
}

/// Lightweight native Markdown block renderer for AI meeting summaries (headings, bullets, body).
pub fn markdown_view(markdown: &str, palette: Palette) -> Div {
    let mut col = div().flex().flex_col().gap_1p5();
    for raw_line in markdown.lines() {
        let line = raw_line.trim_end();
        if line.trim().is_empty() {
            col = col.child(div().h(px(4.0)));
            continue;
        }
        if let Some(h1) = line.strip_prefix("# ") {
            col = col.child(
                div()
                    .pt_2()
                    .text_base()
                    .font_weight(FontWeight::BOLD)
                    .text_color(palette.text)
                    .child(h1.to_string()),
            );
        } else if let Some(h2) = line.strip_prefix("## ") {
            col = col.child(
                div()
                    .pt_1p5()
                    .text_sm()
                    .font_weight(FontWeight::SEMIBOLD)
                    .text_color(palette.accent)
                    .child(h2.to_string()),
            );
        } else if let Some(h3) = line.strip_prefix("### ") {
            col = col.child(
                div()
                    .pt_1()
                    .text_sm()
                    .font_weight(FontWeight::SEMIBOLD)
                    .text_color(palette.text)
                    .child(h3.to_string()),
            );
        } else if let Some(bullet) = line
            .trim_start()
            .strip_prefix("- ")
            .or_else(|| line.trim_start().strip_prefix("* "))
        {
            col = col.child(
                div()
                    .flex()
                    .gap_2()
                    .pl_2()
                    .text_sm()
                    .text_color(palette.text)
                    .child(div().text_color(palette.accent).child("•"))
                    .child(div().flex_1().child(bullet.replace("**", ""))),
            );
        } else {
            col = col.child(
                div()
                    .text_sm()
                    .text_color(palette.text)
                    .child(line.replace("**", "")),
            );
        }
    }
    col
}
