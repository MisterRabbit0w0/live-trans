//! Visual tokens for LiveTrans GPUI derived from the product's desktop palette.
//! Supports Dark and Light surfaces plus user accent swatches from `ui.accent`.
use gpui::{hsla, rgb, rgba, Hsla, Rgba, WindowAppearance};

pub const DEFAULT_ACCENT_HEX: &str = "#1767db";

pub const ACCENT_SWATCHES: &[(&str, &str)] = &[
    ("蓝", "#1767db"),
    ("青", "#0b8a7a"),
    ("绿", "#3a8f3e"),
    ("琥珀", "#b7791f"),
    ("橙", "#c2410c"),
    ("玫红", "#c0265e"),
    ("紫", "#7c4dff"),
];

#[derive(Debug, Clone, Copy)]
pub struct Palette {
    pub dark: bool,
    pub canvas: Rgba,
    pub sidebar: Rgba,
    pub surface: Rgba,
    pub surface_alt: Rgba,
    pub surface_hover: Rgba,
    pub input_bg: Rgba,
    pub border: Rgba,
    pub border_strong: Rgba,
    pub text: Rgba,
    pub text_muted: Rgba,
    pub text_subtle: Rgba,
    pub accent: Rgba,
    pub accent_hover: Rgba,
    pub accent_soft: Rgba,
    pub on_accent: Rgba,
    pub success: Rgba,
    pub success_soft: Rgba,
    pub warning: Rgba,
    pub warning_soft: Rgba,
    pub danger: Rgba,
    pub danger_soft: Rgba,
}

pub fn parse_hex_rgb(hex: &str) -> Option<u32> {
    let trimmed = hex.trim().strip_prefix('#')?;
    if trimmed.len() != 6 {
        return None;
    }
    u32::from_str_radix(trimmed, 16).ok()
}

pub fn resolve_palette(
    theme_pref: &str,
    accent_pref: &str,
    window_appearance: WindowAppearance,
) -> Palette {
    let dark = match theme_pref.trim() {
        "light" => false,
        "dark" => true,
        _ => matches!(
            window_appearance,
            WindowAppearance::Dark | WindowAppearance::VibrantDark
        ),
    };

    let accent_hex = parse_hex_rgb(accent_pref)
        .or_else(|| parse_hex_rgb(DEFAULT_ACCENT_HEX))
        .unwrap_or(0x1767db);
    let accent = rgb(accent_hex);
    let accent_hsla: Hsla = accent.into();
    let accent_hover_hsla = hsla(
        accent_hsla.h,
        accent_hsla.s,
        if dark {
            (accent_hsla.l + 0.08).min(0.85)
        } else {
            (accent_hsla.l - 0.06).max(0.18)
        },
        1.0,
    );
    let accent_soft: Rgba = hsla(
        accent_hsla.h,
        accent_hsla.s,
        accent_hsla.l,
        if dark { 0.22 } else { 0.13 },
    )
    .into();

    if dark {
        Palette {
            dark: true,
            canvas: rgb(0x0f1218),
            sidebar: rgb(0x141821),
            surface: rgb(0x181d27),
            surface_alt: rgb(0x1f2533),
            surface_hover: rgb(0x272f40),
            input_bg: rgb(0x121620),
            border: rgba(0xffffff1a),
            border_strong: rgba(0xffffff30),
            text: rgb(0xeef2f8),
            text_muted: rgb(0x9ca7ba),
            text_subtle: rgb(0x6e7a90),
            accent,
            accent_hover: accent_hover_hsla.into(),
            accent_soft,
            on_accent: rgb(0xffffff),
            success: rgb(0x34d399),
            success_soft: hsla(0.44, 0.65, 0.50, 0.18).into(),
            warning: rgb(0xfbbf24),
            warning_soft: hsla(0.11, 0.90, 0.55, 0.18).into(),
            danger: rgb(0xf87171),
            danger_soft: hsla(0.0, 0.85, 0.62, 0.18).into(),
        }
    } else {
        Palette {
            dark: false,
            canvas: rgb(0xf3f5f8),
            sidebar: rgb(0xe9edf3),
            surface: rgb(0xffffff),
            surface_alt: rgb(0xf4f6fa),
            surface_hover: rgb(0xe8edf5),
            input_bg: rgb(0xffffff),
            border: rgba(0x0f172a18),
            border_strong: rgba(0x0f172a33),
            text: rgb(0x111827),
            text_muted: rgb(0x4b5563),
            text_subtle: rgb(0x6b7280),
            accent,
            accent_hover: accent_hover_hsla.into(),
            accent_soft,
            on_accent: rgb(0xffffff),
            success: rgb(0x15803d),
            success_soft: hsla(0.39, 0.70, 0.35, 0.12).into(),
            warning: rgb(0xb45309),
            warning_soft: hsla(0.09, 0.85, 0.40, 0.12).into(),
            danger: rgb(0xdc2626),
            danger_soft: hsla(0.0, 0.75, 0.50, 0.11).into(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hex_parser_accepts_six_digit_colors_only() {
        assert_eq!(parse_hex_rgb("#1767db"), Some(0x1767db));
        assert_eq!(parse_hex_rgb("system"), None);
        assert_eq!(parse_hex_rgb("#fff"), None);
    }

    #[test]
    fn resolve_palette_respects_explicit_and_system_theme() {
        let light = resolve_palette("light", "#0b8a7a", WindowAppearance::Dark);
        assert!(!light.dark);
        assert_eq!(light.accent, rgb(0x0b8a7a));

        let dark = resolve_palette("system", "system", WindowAppearance::Dark);
        assert!(dark.dark);
        assert_eq!(dark.accent, rgb(0x1767db));
    }
}
