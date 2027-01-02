//! Craft-grade LiveTrans GPUI UI primitives: flat hairline surface groups, segmented controls,
//! vector-icon buttons, 18-segment broadcast acoustic dB meter, radio list rows, borderless
//! status dots, broadcast bilingual subtitles, and rich Markdown rendering.
use gpui::{
    div, prelude::*, px, relative, rgb, rgba, AnyElement, ClickEvent, Div, ElementId, FontWeight,
    HighlightStyle, SharedString, StyledText, Window,
};

use crate::components::icons::icon;
use crate::theme::{mono_font_family, Palette};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ButtonVariant {
    Primary,
    Active,
    Secondary,
    Quiet,
    Danger,
}

/// Compact 1-line page header bar (Forma UI desktop: title + optional right control, zero fluff).
pub fn page_header(title: impl Into<SharedString>, palette: Palette) -> Div {
    div()
        .flex()
        .items_center()
        .justify_between()
        .gap_3()
        .pb_1()
        .child(
            div()
                .text_size(px(19.0))
                .font_weight(FontWeight::SEMIBOLD)
                .text_color(palette.text)
                .child(title.into()),
        )
}

/// Section heading positioned with clear vertical rhythm (more space above than below).
pub fn section_heading(title: impl Into<SharedString>, palette: Palette) -> Div {
    div()
        .pt_2()
        .pb_1()
        .text_size(px(12.5))
        .font_weight(FontWeight::SEMIBOLD)
        .text_color(palette.text_muted)
        .child(title.into())
}

/// Flat 1px-bordered surface group with concentric 10px corners; separate rows inside with `hairline`.
pub fn surface_group(palette: Palette) -> Div {
    div()
        .flex()
        .flex_col()
        .rounded(px(10.0))
        .bg(palette.surface)
        .border_1()
        .border_color(palette.border)
        .overflow_hidden()
}

pub fn hairline(palette: Palette) -> Div {
    div().w_full().h(px(1.0)).bg(palette.hairline)
}

/// Horizontal setting row inside a `surface_group`: label left, control right.
pub fn setting_row(
    label: impl Into<SharedString>,
    note: Option<&str>,
    palette: Palette,
    control: impl IntoElement,
) -> Div {
    let mut left = div().flex_1().min_w(px(0.0)).flex().flex_col().gap_0p5().child(
        div()
            .text_size(px(13.0))
            .text_color(palette.text)
            .child(label.into()),
    );
    if let Some(n) = note {
        if !n.is_empty() {
            left = left.child(
                div()
                    .text_size(px(11.5))
                    .text_color(palette.text_subtle)
                    .child(n.to_string()),
            );
        }
    }
    div()
        .flex()
        .items_center()
        .justify_between()
        .gap_4()
        .min_h(px(44.0))
        .px_4()
        .py_2()
        .child(left)
        .child(control)
}

/// Stacked form field row inside a `surface_group` with optional right-aligned format cue & inline error.
pub fn field_row(
    label: impl Into<SharedString>,
    cue: Option<&str>,
    error: Option<&str>,
    palette: Palette,
    control: impl IntoElement,
) -> Div {
    let mut header = div()
        .flex()
        .items_center()
        .justify_between()
        .gap_3()
        .child(
            div()
                .text_size(px(13.0))
                .font_weight(FontWeight::MEDIUM)
                .text_color(palette.text)
                .child(label.into()),
        );
    if let Some(c) = cue {
        if !c.is_empty() {
            header = header.child(
                div()
                    .text_size(px(11.5))
                    .text_color(palette.text_subtle)
                    .child(c.to_string()),
            );
        }
    }
    let mut col = div()
        .flex()
        .flex_col()
        .gap_2()
        .px_4()
        .py_3()
        .child(header)
        .child(control);
    if let Some(err) = error {
        if !err.is_empty() {
            col = col.child(
                div()
                    .text_size(px(12.0))
                    .text_color(palette.danger)
                    .child(err.to_string()),
            );
        }
    }
    col
}

pub fn button(
    id: impl Into<ElementId>,
    label: impl Into<SharedString>,
    variant: ButtonVariant,
    disabled: bool,
    palette: Palette,
    on_click: impl Fn(&ClickEvent, &mut Window, &mut gpui::App) + 'static,
) -> AnyElement {
    button_impl(id, None, Some(label.into()), variant, disabled, palette, on_click)
}

pub fn button_with_icon(
    id: impl Into<ElementId>,
    icon_name: &'static str,
    label: impl Into<SharedString>,
    variant: ButtonVariant,
    disabled: bool,
    palette: Palette,
    on_click: impl Fn(&ClickEvent, &mut Window, &mut gpui::App) + 'static,
) -> AnyElement {
    button_impl(
        id,
        Some(icon_name),
        Some(label.into()),
        variant,
        disabled,
        palette,
        on_click,
    )
}

pub fn icon_button(
    id: impl Into<ElementId>,
    icon_name: &'static str,
    variant: ButtonVariant,
    disabled: bool,
    palette: Palette,
    on_click: impl Fn(&ClickEvent, &mut Window, &mut gpui::App) + 'static,
) -> AnyElement {
    button_impl(id, Some(icon_name), None, variant, disabled, palette, on_click)
}

fn button_impl(
    id: impl Into<ElementId>,
    icon_name: Option<&'static str>,
    label: Option<SharedString>,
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
        ButtonVariant::Active => (
            palette.accent_soft,
            palette.accent_soft,
            palette.accent_fg,
            palette.accent_border,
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

    let icon_only = label.is_none();
    let mut el = div()
        .id(id)
        .flex()
        .items_center()
        .justify_center()
        .gap_1p5()
        .h(px(30.0))
        .rounded(px(7.0))
        .bg(bg)
        .border_1()
        .border_color(border)
        .text_size(px(13.0))
        .font_weight(FontWeight::MEDIUM)
        .text_color(fg);

    el = if icon_only { el.w(px(30.0)) } else { el.px_3() };

    if let Some(name) = icon_name {
        el = el.child(icon(name, 14.0, fg));
    }
    if let Some(lbl) = label {
        el = el.child(lbl);
    }

    if disabled {
        el = el.opacity(0.42);
    } else {
        el = el
            .hover(move |s| {
                if variant == ButtonVariant::Quiet {
                    s.bg(hover_bg).text_color(palette.text)
                } else {
                    s.bg(hover_bg)
                }
            })
            .on_click(move |ev, window, cx| {
                cx.stop_propagation();
                on_click(ev, window, cx);
            });
    }
    el.into_any_element()
}

/// Recessed flush desktop segmented control for 2–4 mutually exclusive modes.
pub fn segmented_control(
    id_prefix: &'static str,
    options: &[(&str, &str)],
    selected: &str,
    palette: Palette,
    on_select: impl Fn(String, &mut Window, &mut gpui::App) + Clone + 'static,
) -> Div {
    let mut track = div()
        .flex()
        .items_center()
        .gap_0p5()
        .p(px(2.0))
        .rounded(px(8.0))
        .bg(palette.well)
        .border_1()
        .border_color(palette.border);

    for (idx, (label, value)) in options.iter().enumerate() {
        let active = *value == selected;
        let val_s = (*value).to_string();
        let cb = on_select.clone();
        track = track.child(
            div()
                .id((id_prefix, idx))
                .px_2p5()
                .h(px(26.0))
                .rounded(px(6.0))
                .flex()
                .items_center()
                .justify_center()
                .text_size(px(12.5))
                .font_weight(if active {
                    FontWeight::SEMIBOLD
                } else {
                    FontWeight::NORMAL
                })
                .bg(if active {
                    palette.surface
                } else {
                    rgba(0x00000000)
                })
                .border_1()
                .border_color(if active {
                    palette.border_strong
                } else {
                    rgba(0x00000000)
                })
                .text_color(if active {
                    palette.text
                } else {
                    palette.text_muted
                })
                .hover(move |s| {
                    if active {
                        s
                    } else {
                        s.text_color(palette.text)
                    }
                })
                .on_click(move |_ev, window, cx| cb(val_s.clone(), window, cx))
                .child((*label).to_string()),
        );
    }
    track
}

/// Compact selectable choice strip for multi-option lists like languages or presets.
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
                .h(px(28.0))
                .rounded(px(6.0))
                .flex()
                .items_center()
                .border_1()
                .text_size(px(12.5))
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
                    palette.accent_border
                } else {
                    palette.border
                })
                .text_color(if active {
                    palette.accent_fg
                } else {
                    palette.text
                })
                .hover(move |s| {
                    if active {
                        s
                    } else {
                        s.bg(palette.surface_hover).border_color(palette.border_strong)
                    }
                })
                .on_click(move |_ev, window, cx| cb(val_clone.clone(), window, cx))
                .child(label.clone()),
        );
    }
    row
}

pub fn toggle_switch(
    id: impl Into<ElementId>,
    checked: bool,
    palette: Palette,
    on_toggle: impl Fn(bool, &mut Window, &mut gpui::App) + 'static,
) -> AnyElement {
    let track_bg = if checked { palette.accent } else { palette.well };
    let thumb_offset = if checked { px(17.0) } else { px(2.0) };
    let next_val = !checked;

    div()
        .id(id)
        .flex()
        .items_center()
        .flex_none()
        .w(px(36.0))
        .h(px(20.0))
        .rounded(px(10.0))
        .bg(track_bg)
        .border_1()
        .border_color(if checked {
            palette.accent
        } else {
            palette.border_strong
        })
        .on_click(move |_ev, window, cx| {
            cx.stop_propagation();
            on_toggle(next_val, window, cx);
        })
        .child(
            div()
                .ml(thumb_offset)
                .size(px(14.0))
                .rounded(px(7.0))
                .bg(rgb(0xffffff)),
        )
        .into_any_element()
}

/// Hairline toggle setting row inside a `surface_group`.
pub fn toggle_row(
    id: impl Into<ElementId>,
    label: impl Into<SharedString>,
    note: Option<&str>,
    checked: bool,
    palette: Palette,
    on_toggle: impl Fn(bool, &mut Window, &mut gpui::App) + 'static,
) -> AnyElement {
    let track_bg = if checked { palette.accent } else { palette.well };
    let thumb_offset = if checked { px(17.0) } else { px(2.0) };
    let next_val = !checked;

    let mut left = div().flex_1().min_w(px(0.0)).flex().flex_col().gap_0p5().child(
        div()
            .text_size(px(13.0))
            .text_color(palette.text)
            .child(label.into()),
    );
    if let Some(n) = note {
        if !n.is_empty() {
            left = left.child(
                div()
                    .text_size(px(11.5))
                    .text_color(palette.text_subtle)
                    .child(n.to_string()),
            );
        }
    }

    div()
        .id(id)
        .flex()
        .items_center()
        .justify_between()
        .gap_4()
        .min_h(px(44.0))
        .px_4()
        .py_2()
        .hover(move |s| s.bg(palette.surface_alt))
        .on_click(move |_ev, window, cx| {
            cx.stop_propagation();
            on_toggle(next_val, window, cx);
        })
        .child(left)
        .child(
            div()
                .flex()
                .items_center()
                .flex_none()
                .w(px(36.0))
                .h(px(20.0))
                .rounded(px(10.0))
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
                        .size(px(14.0))
                        .rounded(px(7.0))
                        .bg(rgb(0xffffff)),
                ),
        )
        .into_any_element()
}

/// Borderless semantic status dot + label (Forma UI: replaces repetitive status pills).
pub fn status_dot(label: impl Into<SharedString>, tone: &str, palette: Palette) -> Div {
    let (dot, fg) = match tone {
        "success" => (palette.success, palette.success),
        "warning" => (palette.warning, palette.warning),
        "danger" => (palette.danger, palette.danger),
        "accent" => (palette.accent, palette.accent),
        _ => (palette.text_subtle, palette.text_muted),
    };
    div()
        .flex()
        .items_center()
        .gap_1p5()
        .flex_none()
        .child(div().size(px(7.0)).rounded(px(4.0)).bg(dot))
        .child(
            div()
                .text_size(px(12.0))
                .font_weight(FontWeight::MEDIUM)
                .text_color(fg)
                .child(label.into()),
        )
}

/// Crisp radio indicator circle for selectable engine/device rows.
pub fn radio_dot(selected: bool, palette: Palette) -> Div {
    let mut ring = div()
        .size(px(15.0))
        .rounded(px(8.0))
        .flex_none()
        .flex()
        .items_center()
        .justify_center()
        .border_1()
        .border_color(if selected {
            palette.accent
        } else {
            palette.text_subtle
        })
        .bg(if selected {
            palette.accent
        } else {
            rgba(0x00000000)
        });
    if selected {
        ring = ring.child(div().size(px(5.0)).rounded(px(3.0)).bg(rgb(0xffffff)));
    }
    ring
}

pub fn progress_bar(progress: f64, palette: Palette) -> Div {
    let pct = if progress < 0.0 {
        0.35
    } else {
        progress.clamp(0.0, 1.0) as f32
    };
    div()
        .w_full()
        .h(px(4.0))
        .rounded(px(2.0))
        .bg(palette.well)
        .overflow_hidden()
        .child(
            div()
                .h_full()
                .w(relative(pct))
                .rounded(px(2.0))
                .bg(palette.accent),
        )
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
        (palette.accent_soft, palette.accent_border, palette.text)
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
        .child(
            div()
                .flex_1()
                .text_size(px(12.5))
                .text_color(fg)
                .child(message.to_string()),
        );
    if let Some(cb) = on_dismiss {
        row = row.child(icon_button(
            "notice-dismiss",
            "close",
            ButtonVariant::Quiet,
            false,
            palette,
            move |ev, w, cx| cb(ev, w, cx),
        ));
    }
    row
}

/// 18-segment broadcast acoustic dB / VAD meter driven by real `audio_level.rms_db`.
pub fn acoustic_meter(rms_db: f64, in_speech: bool, active: bool, palette: Palette) -> Div {
    const SEGMENTS: usize = 18;
    let norm = if active {
        ((rms_db + 60.0) / 60.0).clamp(0.0, 1.0)
    } else {
        0.0
    };
    let lit = (norm * SEGMENTS as f64).round() as usize;

    let mut bars = div().flex().items_end().gap(px(2.0)).h(px(16.0));
    for i in 0..SEGMENTS {
        let is_lit = i < lit;
        let seg_h = if i < 6 {
            10.0
        } else if i < 12 {
            13.0
        } else {
            16.0
        };
        let color = if !is_lit {
            palette.well
        } else if i >= 15 {
            palette.danger
        } else if i >= 12 {
            palette.warning
        } else if in_speech {
            palette.success
        } else {
            palette.accent
        };
        bars = bars.child(
            div()
                .w(px(3.0))
                .h(px(seg_h))
                .rounded(px(1.5))
                .bg(color),
        );
    }

    let db_text = if !active {
        "-- dB".to_string()
    } else if rms_db <= -59.5 {
        "-60 dB".to_string()
    } else {
        format!("{:.0} dB", rms_db)
    };

    div()
        .flex()
        .items_center()
        .gap_2p5()
        .px_2p5()
        .h(px(28.0))
        .rounded(px(7.0))
        .bg(palette.surface_alt)
        .border_1()
        .border_color(palette.border)
        .child(
            div()
                .size(px(6.0))
                .rounded(px(3.0))
                .bg(if !active {
                    palette.text_subtle
                } else if in_speech {
                    palette.success
                } else {
                    palette.accent
                }),
        )
        .child(bars)
        .child(
            div()
                .min_w(px(42.0))
                .flex()
                .justify_end()
                .font_family(mono_font_family())
                .text_size(px(11.5))
                .text_color(if active {
                    palette.text_muted
                } else {
                    palette.text_subtle
                })
                .child(db_text),
        )
}

/// Broadcast bilingual subtitle entry (supports committed/unstable draft split & streaming cursor).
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

    let orig_size = (font_size * 0.72).max(11.5);
    let primary_fg = if on_dark { rgb(0xf8fafc) } else { palette.text };
    let secondary_fg = if on_dark {
        rgba(0xd6e0eecc)
    } else {
        palette.text_muted
    };
    let unstable_fg = if on_dark {
        rgba(0xcbd5e1d4)
    } else {
        palette.text_subtle
    };

    let has_trans = !translation.trim().is_empty() && translation.trim() != original.trim();

    if show_original && !original.trim().is_empty() {
        let mut highlights: Vec<(std::ops::Range<usize>, HighlightStyle)> = Vec::new();
        if !unstable.is_empty() && original.ends_with(unstable) {
            let mut split_at = original.len() - unstable.len();
            // Snap mid-word Latin/numeric boundaries back to word start so words never change color mid-glyph.
            if split_at > 0 && split_at < original.len() {
                let bytes = original.as_bytes();
                if bytes[split_at - 1].is_ascii_alphanumeric() && bytes[split_at].is_ascii_alphanumeric() {
                    while split_at > 0 && bytes[split_at - 1].is_ascii_alphanumeric() {
                        split_at -= 1;
                    }
                }
            }
            highlights.push((
                split_at..original.len(),
                HighlightStyle {
                    color: Some(unstable_fg.into()),
                    ..Default::default()
                },
            ));
        }
        let mut orig_line = div()
            .w_full()
            .min_w(px(0.0))
            .text_size(px(if has_trans { orig_size } else { font_size }))
            .text_color(if has_trans { secondary_fg } else { primary_fg })
            .child(StyledText::new(original.to_string()).with_highlights(highlights));
        if centered {
            orig_line = orig_line.text_center();
        }
        col = col.child(orig_line);
    }

    if has_trans {
        let mut line = div()
            .flex()
            .items_center()
            .gap_1()
            .text_size(px(font_size))
            .font_weight(FontWeight::MEDIUM)
            .text_color(if draft { secondary_fg } else { primary_fg })
            .child(translation.to_string());
        if centered {
            line = line.justify_center();
        }
        if streaming {
            line = line.child(
                div()
                    .w(px(2.0))
                    .h(px((font_size * 0.85).max(12.0)))
                    .rounded(px(1.0))
                    .bg(palette.accent),
            );
        }
        col = col.child(line);
    } else if !show_original && !original.trim().is_empty() {
        col = col.child(
            div()
                .text_size(px(font_size))
                .text_color(if draft { secondary_fg } else { primary_fg })
                .child(original.to_string()),
        );
    }

    if draft {
        col = col.opacity(0.82);
    }
    col
}

/// Render inline `**bold**` segments with native GPUI text wrapping (no flex-row clipping).
fn inline_md_line(text: &str, palette: Palette) -> Div {
    let mut plain = String::with_capacity(text.len());
    let mut highlights: Vec<(std::ops::Range<usize>, HighlightStyle)> = Vec::new();
    let bold_style = HighlightStyle {
        font_weight: Some(FontWeight::SEMIBOLD),
        color: Some(palette.text.into()),
        ..Default::default()
    };
    for (idx, seg) in text.split("**").enumerate() {
        if seg.is_empty() {
            continue;
        }
        let start = plain.len();
        plain.push_str(seg);
        let end = plain.len();
        if idx % 2 == 1 {
            highlights.push((start..end, bold_style));
        }
    }
    div()
        .w_full()
        .min_w(px(0.0))
        .text_size(px(13.5))
        .line_height(px(21.5))
        .text_color(palette.text)
        .child(StyledText::new(plain).with_highlights(highlights))
}

/// Structured Markdown document renderer for AI meeting summaries.
pub fn markdown_view(markdown: &str, palette: Palette) -> Div {
    let mut col = div().w_full().min_w(px(0.0)).flex().flex_col().gap_1p5();
    let mut in_code = false;
    let mut code_buf: Vec<String> = Vec::new();

    for raw_line in markdown.lines() {
        let line = raw_line.trim_end();
        if line.trim_start().starts_with("```") {
            if in_code {
                col = col.child(
                    div()
                        .w_full()
                        .min_w(px(0.0))
                        .my_1()
                        .p_3()
                        .rounded(px(7.0))
                        .bg(palette.well)
                        .border_1()
                        .border_color(palette.border)
                        .font_family(mono_font_family())
                        .text_size(px(12.0))
                        .text_color(palette.text)
                        .child(code_buf.join("\n")),
                );
                code_buf.clear();
                in_code = false;
            } else {
                in_code = true;
            }
            continue;
        }
        if in_code {
            code_buf.push(line.to_string());
            continue;
        }
        if line.trim().is_empty() {
            col = col.child(div().h(px(4.0)));
            continue;
        }
        if line.trim() == "---" || line.trim() == "***" {
            col = col.child(div().my_1p5().child(hairline(palette)));
            continue;
        }
        if let Some(h1) = line.strip_prefix("# ") {
            col = col.child(
                div()
                    .w_full()
                    .min_w(px(0.0))
                    .pt_2()
                    .pb_0p5()
                    .text_size(px(16.0))
                    .font_weight(FontWeight::BOLD)
                    .text_color(palette.text)
                    .child(h1.to_string()),
            );
        } else if let Some(h2) = line.strip_prefix("## ") {
            col = col.child(
                div()
                    .w_full()
                    .min_w(px(0.0))
                    .pt_2p5()
                    .pb_0p5()
                    .text_size(px(14.0))
                    .font_weight(FontWeight::SEMIBOLD)
                    .text_color(palette.accent)
                    .child(h2.to_string()),
            );
        } else if let Some(h3) = line.strip_prefix("### ") {
            col = col.child(
                div()
                    .w_full()
                    .min_w(px(0.0))
                    .pt_1p5()
                    .text_size(px(13.5))
                    .font_weight(FontWeight::SEMIBOLD)
                    .text_color(palette.text)
                    .child(h3.to_string()),
            );
        } else if let Some(quote) = line.trim_start().strip_prefix("> ") {
            col = col.child(
                div()
                    .w_full()
                    .min_w(px(0.0))
                    .pl_3()
                    .py_1()
                    .border_l_2()
                    .border_color(palette.border_strong)
                    .text_size(px(13.0))
                    .text_color(palette.text_muted)
                    .child(quote.replace("**", "")),
            );
        } else if let Some(bullet) = line
            .trim_start()
            .strip_prefix("- ")
            .or_else(|| line.trim_start().strip_prefix("* "))
        {
            if let Some(task) = bullet
                .strip_prefix("[ ] ")
                .or_else(|| bullet.strip_prefix("[x] "))
                .or_else(|| bullet.strip_prefix("[X] "))
            {
                let done = bullet.starts_with("[x]") || bullet.starts_with("[X]");
                let mut box_el = div()
                    .mt(px(4.0))
                    .size(px(14.0))
                    .rounded(px(3.5))
                    .flex_none()
                    .flex()
                    .items_center()
                    .justify_center()
                    .border_1()
                    .border_color(if done {
                        palette.accent
                    } else {
                        palette.text_subtle
                    })
                    .bg(if done {
                        palette.accent
                    } else {
                        rgba(0x00000000)
                    });
                if done {
                    box_el = box_el.child(icon("check", 10.0, rgb(0xffffff)));
                }
                col = col.child(
                    div()
                        .w_full()
                        .min_w(px(0.0))
                        .flex()
                        .items_start()
                        .gap_2p5()
                        .pl_0p5()
                        .child(box_el)
                        .child(div().flex_1().min_w(px(0.0)).child(inline_md_line(task, palette))),
                );
            } else {
                col = col.child(
                    div()
                        .w_full()
                        .min_w(px(0.0))
                        .flex()
                        .items_start()
                        .gap_2p5()
                        .pl_1()
                        .child(
                            div()
                                .mt(px(8.5))
                                .size(px(5.0))
                                .rounded(px(3.0))
                                .flex_none()
                                .bg(palette.accent),
                        )
                        .child(div().flex_1().min_w(px(0.0)).child(inline_md_line(bullet, palette))),
                );
            }
        } else {
            col = col.child(inline_md_line(line, palette));
        }
    }
    col
}
