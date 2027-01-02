//! Vector icon & brand mark helpers backed by GPUI's GPU-cached `svg()` renderer.
use gpui::{div, prelude::*, px, rgb, svg, Div, Rgba};

use crate::theme::Palette;

pub fn icon(name: &'static str, size_px: f32, color: Rgba) -> impl IntoElement {
    svg()
        .path(format!("icons/{name}.svg"))
        .size(px(size_px))
        .flex_none()
        .text_color(color)
}

/// Vector icon that inherits `text_color` from its parent (e.g. hover color swaps).
pub fn icon_inherited(name: &'static str, size_px: f32) -> impl IntoElement {
    svg()
        .path(format!("icons/{name}.svg"))
        .size(px(size_px))
        .flex_none()
}

/// 3-layer LiveTrans speech-wave logo tinted dynamically to the active brand accent.
pub fn brand_mark(size_px: f32, palette: Palette) -> Div {
    div()
        .relative()
        .size(px(size_px))
        .flex_none()
        .child(
            svg()
                .path("brand/back.svg")
                .size(px(size_px))
                .absolute()
                .top_0()
                .left_0()
                .text_color(palette.accent_muted),
        )
        .child(
            svg()
                .path("brand/front.svg")
                .size(px(size_px))
                .absolute()
                .top_0()
                .left_0()
                .text_color(palette.accent),
        )
        .child(
            svg()
                .path("brand/wave.svg")
                .size(px(size_px))
                .absolute()
                .top_0()
                .left_0()
                .text_color(rgb(0xffffff)),
        )
}
