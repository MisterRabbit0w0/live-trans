//! Interactive pixel-accurate GPUI horizontal slider with click-to-seek, drag-to-scrub,
//! tabular value readout, and optional fine-step `−`/`+` controls.
use std::sync::Arc;

use gpui::{
    canvas, div, fill, point, prelude::*, px, rgb, size, App, Bounds, Corners, DispatchPhase,
    Edges, MouseButton, MouseDownEvent, MouseMoveEvent, PaintQuad, Pixels, SharedString, Window,
};

use crate::components::icons::icon;
use crate::theme::{mono_font_family, Palette};

pub fn snap_slider_value(ratio: f64, min: f64, max: f64, step: f64) -> f64 {
    let clamped = ratio.clamp(0.0, 1.0);
    let raw = min + clamped * (max - min);
    if step <= 0.0 {
        return raw.clamp(min, max);
    }
    let steps = ((raw - min) / step).round();
    let snapped = min + steps * step;
    // Eliminate floating-point tail artifacts (e.g. 0.35000000000000003).
    let rounded = (snapped * 10_000.0).round() / 10_000.0;
    rounded.clamp(min, max)
}

fn compute_ratio(bounds: Bounds<Pixels>, cursor_x: Pixels) -> f64 {
    let width: f32 = bounds.size.width.into();
    if width <= 1.0 {
        return 0.0;
    }
    let left: f32 = bounds.origin.x.into();
    let x: f32 = cursor_x.into();
    ((x - left) / width).clamp(0.0, 1.0) as f64
}

pub fn slider_row(
    id_prefix: &'static str,
    label: impl Into<SharedString>,
    display_value: String,
    value: f64,
    min: f64,
    max: f64,
    step: f64,
    note: Option<&str>,
    palette: Palette,
    on_change: impl Fn(f64, &mut Window, &mut App) + Send + Sync + 'static,
) -> impl IntoElement {
    let cb = Arc::new(on_change);
    let cb_down = Arc::clone(&cb);
    let cb_move = Arc::clone(&cb);
    let cb_dec = Arc::clone(&cb);
    let cb_inc = Arc::clone(&cb);

    let pct = if (max - min).abs() < f64::EPSILON {
        0.0
    } else {
        ((value - min) / (max - min)).clamp(0.0, 1.0) as f32
    };

    let can_dec = value > min + step * 0.25;
    let can_inc = value < max - step * 0.25;

    let track = canvas(
        move |_bounds, _window, _cx| {},
        move |bounds, (), window, _cx| {
            let w: f32 = bounds.size.width.into();
            let h: f32 = bounds.size.height.into();
            let track_h = 4.0f32;
            let track_y = bounds.origin.y + px((h - track_h) * 0.5);
            let thumb_d = 14.0f32;
            let usable_w = (w - thumb_d).max(1.0);
            let thumb_cx = bounds.origin.x + px(thumb_d * 0.5 + usable_w * pct);

            // Base rail
            window.paint_quad(fill(
                Bounds::new(point(bounds.origin.x, track_y), size(px(w), px(track_h))),
                palette.well,
            ).corner_radii(Corners::all(px(2.0))));

            // Filled accent progress
            let fill_w = (thumb_cx - bounds.origin.x).max(px(4.0));
            window.paint_quad(fill(
                Bounds::new(point(bounds.origin.x, track_y), size(fill_w, px(track_h))),
                palette.accent,
            ).corner_radii(Corners::all(px(2.0))));

            // Crisp circular thumb with accent halo border
            let thumb_bounds = Bounds::new(
                point(
                    thumb_cx - px(thumb_d * 0.5),
                    bounds.origin.y + px((h - thumb_d) * 0.5),
                ),
                size(px(thumb_d), px(thumb_d)),
            );
            window.paint_quad(PaintQuad {
                bounds: thumb_bounds,
                corner_radii: Corners::all(px(thumb_d * 0.5)),
                background: rgb(0xffffff).into(),
                border_widths: Edges::all(px(1.5)),
                border_color: palette.accent.into(),
                border_style: Default::default(),
            });

            // Click-to-seek
            let down_cb = Arc::clone(&cb_down);
            window.on_mouse_event(move |ev: &MouseDownEvent, phase, window, cx| {
                if phase == DispatchPhase::Bubble
                    && ev.button == MouseButton::Left
                    && bounds.contains(&ev.position)
                {
                    let ratio = compute_ratio(bounds, ev.position.x);
                    let next = snap_slider_value(ratio, min, max, step);
                    if (next - value).abs() >= step * 0.1 {
                        down_cb(next, window, cx);
                    }
                    cx.stop_propagation();
                }
            });

            // Smooth drag-to-scrub with vertical tolerance band
            let move_cb = Arc::clone(&cb_move);
            window.on_mouse_event(move |ev: &MouseMoveEvent, phase, window, cx| {
                if phase == DispatchPhase::Bubble && ev.pressed_button == Some(MouseButton::Left) {
                    let y: f32 = ev.position.y.into();
                    let top: f32 = bounds.origin.y.into();
                    let bottom: f32 = (bounds.origin.y + bounds.size.height).into();
                    let x: f32 = ev.position.x.into();
                    let left: f32 = bounds.origin.x.into();
                    let right: f32 = (bounds.origin.x + bounds.size.width).into();
                    if y >= top - 18.0 && y <= bottom + 18.0 && x >= left - 24.0 && x <= right + 24.0
                    {
                        let ratio = compute_ratio(bounds, ev.position.x);
                        let next = snap_slider_value(ratio, min, max, step);
                        if (next - value).abs() >= step * 0.1 {
                            move_cb(next, window, cx);
                        }
                    }
                }
            });
        },
    )
    .w(px(164.0))
    .h(px(26.0));

    let dec_btn = {
        let mut el = div()
            .id((id_prefix, 0usize))
            .size(px(24.0))
            .rounded(px(6.0))
            .flex()
            .items_center()
            .justify_center()
            .bg(palette.surface_alt)
            .border_1()
            .border_color(palette.border)
            .child(icon("minus", 12.0, palette.text_muted));
        if can_dec {
            let next = snap_slider_value((value - step - min) / (max - min), min, max, step);
            el = el
                .hover(move |s| s.bg(palette.surface_hover).border_color(palette.border_strong))
                .on_click(move |_ev, window, cx| cb_dec(next, window, cx));
        } else {
            el = el.opacity(0.35);
        }
        el
    };

    let inc_btn = {
        let mut el = div()
            .id((id_prefix, 1usize))
            .size(px(24.0))
            .rounded(px(6.0))
            .flex()
            .items_center()
            .justify_center()
            .bg(palette.surface_alt)
            .border_1()
            .border_color(palette.border)
            .child(icon("plus", 12.0, palette.text_muted));
        if can_inc {
            let next = snap_slider_value((value + step - min) / (max - min), min, max, step);
            el = el
                .hover(move |s| s.bg(palette.surface_hover).border_color(palette.border_strong))
                .on_click(move |_ev, window, cx| cb_inc(next, window, cx));
        } else {
            el = el.opacity(0.35);
        }
        el
    };

    let mut label_col = div().flex_1().min_w(px(0.0)).flex().flex_col().gap_0p5().child(
        div()
            .text_size(px(13.0))
            .text_color(palette.text)
            .child(label.into()),
    );
    if let Some(n) = note {
        if !n.is_empty() {
            label_col = label_col.child(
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
        .child(label_col)
        .child(
            div()
                .flex()
                .items_center()
                .gap_2p5()
                .flex_none()
                .child(dec_btn)
                .child(track)
                .child(inc_btn)
                .child(
                    div()
                        .min_w(px(62.0))
                        .flex()
                        .justify_end()
                        .font_family(mono_font_family())
                        .text_size(px(12.0))
                        .text_color(palette.text_muted)
                        .child(display_value),
                ),
        )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn snap_slider_respects_bounds_and_step() {
        assert_eq!(snap_slider_value(0.0, 10.0, 48.0, 2.0), 10.0);
        assert_eq!(snap_slider_value(1.0, 10.0, 48.0, 2.0), 48.0);
        assert_eq!(snap_slider_value(0.5, 0.0, 1.0, 0.05), 0.5);
        assert_eq!(snap_slider_value(0.351, 0.10, 0.90, 0.05), 0.4);
        assert_eq!(snap_slider_value(-0.5, 300.0, 2400.0, 40.0), 300.0);
    }
}
