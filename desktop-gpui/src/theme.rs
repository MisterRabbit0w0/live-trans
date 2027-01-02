//! Visual tokens for LiveTrans GPUI inherited from the product's desktop palette
//! (`material.ts` seed `#1767db`, harmonized `#2e9d6e` live green, flat hairline surfaces).
use gpui::{hsla, rgb, rgba, Hsla, Rgba, WindowAppearance};

pub const DEFAULT_ACCENT_HEX: &str = "#1767db";

pub const ACCENT_SWATCHES: &[(&str, &str)] = &[
    ("钴蓝", "#1767db"),
    ("青碧", "#0b8a7a"),
    ("松绿", "#2e9d6e"),
    ("琥珀", "#b7791f"),
    ("赤陶", "#c2410c"),
    ("绯红", "#c0265e"),
    ("靛紫", "#7c4dff"),
];

/// Host OS UI font family with crisp CJK + Latin rendering.
pub fn ui_font_family() -> &'static str {
    #[cfg(target_os = "windows")]
    {
        "Segoe UI Variable Text"
    }
    #[cfg(target_os = "macos")]
    {
        ".AppleSystemUIFont"
    }
    #[cfg(not(any(target_os = "windows", target_os = "macos")))]
    {
        "Noto Sans CJK SC"
    }
}

/// Host OS tabular monospace face for dB readouts, timestamps, latency ms, and URLs.
pub fn mono_font_family() -> &'static str {
    #[cfg(target_os = "windows")]
    {
        "Cascadia Mono"
    }
    #[cfg(target_os = "macos")]
    {
        "SF Mono"
    }
    #[cfg(not(any(target_os = "windows", target_os = "macos")))]
    {
        "DejaVu Sans Mono"
    }
}

#[derive(Debug, Clone, Copy)]
pub struct Palette {
    pub dark: bool,
    pub canvas: Rgba,
    pub sidebar: Rgba,
    pub surface: Rgba,
    pub surface_alt: Rgba,
    pub surface_hover: Rgba,
    pub well: Rgba,
    pub input_bg: Rgba,
    pub border: Rgba,
    pub border_strong: Rgba,
    pub hairline: Rgba,
    pub text: Rgba,
    pub text_muted: Rgba,
    pub text_subtle: Rgba,
    pub accent: Rgba,
    pub accent_fg: Rgba,
    pub accent_hover: Rgba,
    pub accent_soft: Rgba,
    pub accent_muted: Rgba,
    pub accent_border: Rgba,
    pub on_accent: Rgba,
    pub success: Rgba,
    pub warning: Rgba,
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
    let raw_accent = rgb(accent_hex);
    let accent_hsla: Hsla = raw_accent.into();

    // Lift low-luminance seeds slightly on obsidian dark grounds so text & focus remain legible.
    let accent_l = if dark {
        accent_hsla.l.clamp(0.54, 0.72)
    } else {
        accent_hsla.l.clamp(0.36, 0.50)
    };
    let accent: Rgba = hsla(accent_hsla.h, accent_hsla.s, accent_l, 1.0).into();
    // High-contrast foreground for text/icons sitting on `accent_soft` tinted fills.
    let accent_fg: Rgba = hsla(
        accent_hsla.h,
        (accent_hsla.s * if dark { 0.85 } else { 1.0 }).min(0.95),
        if dark { 0.78 } else { accent_l.min(0.42) },
        1.0,
    )
    .into();
    let accent_hover: Rgba = hsla(
        accent_hsla.h,
        accent_hsla.s,
        if dark {
            (accent_l + 0.06).min(0.82)
        } else {
            (accent_l - 0.06).max(0.24)
        },
        1.0,
    )
    .into();
    let accent_soft: Rgba = hsla(
        accent_hsla.h,
        accent_hsla.s,
        accent_l,
        if dark { 0.16 } else { 0.10 },
    )
    .into();
    let accent_muted: Rgba = hsla(
        accent_hsla.h,
        (accent_hsla.s * 0.78).min(0.9),
        if dark { 0.74 } else { 0.72 },
        1.0,
    )
    .into();
    let accent_border: Rgba = hsla(
        accent_hsla.h,
        accent_hsla.s,
        accent_l,
        if dark { 0.50 } else { 0.34 },
    )
    .into();

    if dark {
        Palette {
            dark: true,
            canvas: rgb(0x0c0f14),
            sidebar: rgb(0x11151d),
            surface: rgb(0x151a23),
            surface_alt: rgb(0x1b212d),
            surface_hover: rgb(0x222a38),
            well: rgb(0x0a0d12),
            input_bg: rgb(0x0d1118),
            border: rgba(0xffffff14),
            border_strong: rgba(0xffffff26),
            hairline: rgba(0xffffff10),
            text: rgb(0xf1f5f9),
            text_muted: rgb(0xb4c0d2),
            text_subtle: rgb(0x8e9bb0),
            accent,
            accent_fg,
            accent_hover,
            accent_soft,
            accent_muted,
            accent_border,
            on_accent: rgb(0xffffff),
            success: rgb(0x34d399),
            warning: rgb(0xf59e0b),
            danger: rgb(0xf87171),
            danger_soft: hsla(0.0, 0.85, 0.62, 0.16).into(),
        }
    } else {
        Palette {
            dark: false,
            canvas: rgb(0xf5f7fa),
            sidebar: rgb(0xedf0f5),
            surface: rgb(0xffffff),
            surface_alt: rgb(0xf6f8fb),
            surface_hover: rgb(0xe9eef5),
            well: rgb(0xe4e9f0),
            input_bg: rgb(0xffffff),
            border: rgba(0x0f172a15),
            border_strong: rgba(0x0f172a2c),
            hairline: rgba(0x0f172a10),
            text: rgb(0x0f172a),
            text_muted: rgb(0x475569),
            text_subtle: rgb(0x64748b),
            accent,
            accent_fg,
            accent_hover,
            accent_soft,
            accent_muted,
            accent_border,
            on_accent: rgb(0xffffff),
            success: rgb(0x1f885b),
            warning: rgb(0xb45309),
            danger: rgb(0xdc2626),
            danger_soft: hsla(0.0, 0.75, 0.50, 0.10).into(),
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
        assert_ne!(light.canvas, light.surface);

        let dark = resolve_palette("system", "system", WindowAppearance::Dark);
        assert!(dark.dark);
        assert_ne!(dark.canvas, dark.sidebar);
    }
}
