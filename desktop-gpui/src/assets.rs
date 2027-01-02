//! Embedded vector icon assets and the LiveTrans brand mark for GPUI's `AssetSource`.
//! All UI icons inherit LiveTrans's cohesive 1.65px stroke icon set from `Icon.svelte`
//! and `livetrans.svg`, rasterized at 2x DPI directly into GPUI's GPU texture atlas.
use std::borrow::Cow;

use gpui::{AssetSource, Result, SharedString};

fn stroke_svg(body: &str) -> Vec<u8> {
    format!(
        r##"<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="#000" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round">{body}</svg>"##
    )
    .into_bytes()
}

fn fill_svg(view_box: &str, body: &str) -> Vec<u8> {
    format!(
        r##"<svg xmlns="http://www.w3.org/2000/svg" viewBox="{view_box}" fill="#000">{body}</svg>"##
    )
    .into_bytes()
}

fn brand_wave_svg() -> Vec<u8> {
    r##"<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" fill="none" stroke="#000" stroke-linecap="round" stroke-width="4.2"><path d="M16 23v5m9-11v17m9-21v25m9-15v5"/></svg>"##
        .as_bytes()
        .to_vec()
}

fn resolve_asset(path: &str) -> Option<Vec<u8>> {
    match path {
        // 3-layer LiveTrans brand logo (tinted dynamically by theme accent)
        "brand/back.svg" => Some(fill_svg(
            "0 0 64 64",
            r#"<path d="M29 26h17c8 0 14 6 14 14v18l-11-6H29c-8 0-14-6-14-13s6-13 14-13Z"/>"#,
        )),
        "brand/front.svg" => Some(fill_svg(
            "0 0 64 64",
            r#"<path d="M18 5h20c9 0 16 7 16 16v9c0 9-7 16-16 16H21L5 55V21C5 12 10 5 18 5Z"/>"#,
        )),
        "brand/wave.svg" => Some(brand_wave_svg()),

        // Navigation & domain icons
        "icons/overview.svg" => Some(stroke_svg(
            r#"<rect x="3" y="3" width="7.5" height="7.5" rx="2"/><rect x="13.5" y="3" width="7.5" height="7.5" rx="2"/><rect x="3" y="13.5" width="7.5" height="7.5" rx="2"/><rect x="13.5" y="13.5" width="7.5" height="7.5" rx="2"/>"#,
        )),
        "icons/audio.svg" => Some(stroke_svg(
            r#"<path d="M4 10v4M8 6v12M12 3v18M16 7v10M20 10v4"/>"#,
        )),
        "icons/mic.svg" => Some(stroke_svg(
            r#"<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M6 10v1.5a6 6 0 0 0 12 0V10M12 17.5V21M9 21h6"/>"#,
        )),
        "icons/translate.svg" => Some(stroke_svg(
            r#"<path d="M3 5h11M8.5 3v2M6 5c0 6.5 5.5 9.5 5.5 9.5M12 5c0 6.5-8 10.5-8 10.5M13.5 21l4-11 4 11M15.2 17h4.6"/>"#,
        )),
        "icons/subtitles.svg" => Some(stroke_svg(
            r#"<rect x="3" y="5" width="18" height="14" rx="3"/><path d="M7 10.5h10M7 14.5h4.5M14 14.5h3"/>"#,
        )),
        "icons/history.svg" => Some(stroke_svg(
            r#"<path d="M14 2.5H6.5a2 2 0 0 0-2 2v15a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2V8.5l-5.5-6Z"/><path d="M14 2.5v6h5.5M8.5 13h7M8.5 17h5"/>"#,
        )),
        "icons/settings.svg" => Some(stroke_svg(
            r#"<path d="M4 6h16M4 12h16M4 18h16"/><circle cx="9" cy="6" r="2"/><circle cx="15" cy="12" r="2"/><circle cx="10" cy="18" r="2"/>"#,
        )),

        // Transport & actions
        "icons/play.svg" => Some(fill_svg(
            "0 0 24 24",
            r#"<path d="M7.5 5.25a1 1 0 0 1 1.52-.85l10.2 6.75a1 1 0 0 1 0 1.7l-10.2 6.75a1 1 0 0 1-1.52-.85V5.25Z"/>"#,
        )),
        "icons/pause.svg" => Some(fill_svg(
            "0 0 24 24",
            r#"<rect x="6" y="4.5" width="4.2" height="15" rx="1.4"/><rect x="13.8" y="4.5" width="4.2" height="15" rx="1.4"/>"#,
        )),
        "icons/stop.svg" => Some(fill_svg(
            "0 0 24 24",
            r#"<rect x="6" y="6" width="12" height="12" rx="2.2"/>"#,
        )),
        "icons/refresh.svg" => Some(stroke_svg(
            r#"<path d="M20 6v5h-5M4 18v-5h5"/><path d="M6.3 9.2A7 7 0 0 1 18.6 8l1.4 3M17.7 14.8A7 7 0 0 1 5.4 16L4 13"/>"#,
        )),
        "icons/check.svg" => Some(stroke_svg(r#"<path d="m5 12.5 4.5 4.5 9.5-10"/>"#)),
        "icons/close.svg" => Some(stroke_svg(r#"<path d="m6.5 6.5 11 11M17.5 6.5l-11 11"/>"#)),
        "icons/minus.svg" => Some(stroke_svg(r#"<path d="M5 12h14"/>"#)),
        "icons/plus.svg" => Some(stroke_svg(r#"<path d="M12 5v14M5 12h14"/>"#)),
        "icons/maximize.svg" => Some(stroke_svg(r#"<rect x="5.5" y="5.5" width="13" height="13" rx="1.5"/>"#)),
        "icons/restore.svg" => Some(stroke_svg(
            r#"<rect x="5" y="8" width="10.5" height="10.5" rx="1.5"/><path d="M8.5 8V6.5A1.5 1.5 0 0 1 10 5h7.5A1.5 1.5 0 0 1 19 6.5V14a1.5 1.5 0 0 1-1.5 1.5H16"/>"#,
        )),
        "icons/chevron_down.svg" => Some(stroke_svg(r#"<path d="m6.5 9.5 5.5 5.5 5.5-5.5"/>"#)),
        "icons/chevron_right.svg" => Some(stroke_svg(r#"<path d="m9.5 6.5 5.5 5.5-5.5 5.5"/>"#)),
        "icons/arrow.svg" => Some(stroke_svg(r#"<path d="M5 12h14m-5-5 5 5-5 5"/>"#)),
        "icons/folder.svg" => Some(stroke_svg(
            r#"<path d="M3 7a2 2 0 0 1 2-2h4.2l2 2.4H19a2 2 0 0 1 2 2v7.6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7Z"/>"#,
        )),
        "icons/eye.svg" => Some(stroke_svg(
            r#"<path d="M2.5 12s3.5-6.5 9.5-6.5S21.5 12 21.5 12s-3.5 6.5-9.5 6.5S2.5 12 2.5 12Z"/><circle cx="12" cy="12" r="2.8"/>"#,
        )),
        "icons/eye_off.svg" => Some(stroke_svg(
            r#"<path d="m3 3 18 18"/><path d="M10.5 5.7A9.6 9.6 0 0 1 12 5.5c6 0 9.5 6.5 9.5 6.5a15 15 0 0 1-2.8 3.6M6.5 6.9C4 8.7 2.5 12 2.5 12s3.5 6.5 9.5 6.5a9.4 9.4 0 0 0 4.3-1"/><path d="M9.9 10a2.8 2.8 0 0 0 4.1 4.1"/>"#,
        )),
        "icons/sparkles.svg" => Some(stroke_svg(
            r#"<path d="m12 3-1.8 5.4a2 2 0 0 1-1.3 1.3L3.5 11.5l5.4 1.8a2 2 0 0 1 1.3 1.3L12 20l1.8-5.4a2 2 0 0 1 1.3-1.3l5.4-1.8-5.4-1.8a2 2 0 0 1-1.3-1.3L12 3Z"/>"#,
        )),
        "icons/copy.svg" => Some(stroke_svg(
            r#"<rect x="9" y="9" width="11.5" height="11.5" rx="2"/><path d="M6 15H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v1"/>"#,
        )),
        "icons/trash.svg" => Some(stroke_svg(
            r#"<path d="M4 6.5h16M9 6.5V4.8a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v1.7M18 6.5v12.2a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2V6.5M10 11v5.5M14 11v5.5"/>"#,
        )),
        "icons/download.svg" => Some(stroke_svg(
            r#"<path d="M12 4v11.5m0 0-4-4m4 4 4-4M4 18.5h16"/>"#,
        )),
        "icons/search.svg" => Some(stroke_svg(
            r#"<circle cx="10.5" cy="10.5" r="6.5"/><path d="m20 20-4.2-4.2"/>"#,
        )),
        "icons/lock.svg" => Some(stroke_svg(
            r#"<rect x="5" y="10.5" width="14" height="9.5" rx="2"/><path d="M8.5 10.5V7.5a3.5 3.5 0 0 1 7 0v3"/>"#,
        )),
        "icons/unlock.svg" => Some(stroke_svg(
            r#"<rect x="5" y="10.5" width="14" height="9.5" rx="2"/><path d="M8.5 10.5V7.5a3.5 3.5 0 0 1 6.6-1.5"/>"#,
        )),
        "icons/zap.svg" => Some(stroke_svg(
            r#"<path d="M13 2.5 4.5 13.5h6.5l-1 8 8.5-11h-6.5l1-8Z"/>"#,
        )),
        "icons/globe.svg" => Some(stroke_svg(
            r#"<circle cx="12" cy="12" r="8.5"/><path d="M3.5 12h17M12 3.5a13 13 0 0 1 0 17M12 3.5a13 13 0 0 0 0 17"/>"#,
        )),
        "icons/cpu.svg" => Some(stroke_svg(
            r#"<rect x="7" y="7" width="10" height="10" rx="2"/><path d="M9.5 4v3M14.5 4v3M9.5 17v3M14.5 17v3M4 9.5h3M4 14.5h3M17 9.5h3M17 14.5h3"/>"#,
        )),
        "icons/external.svg" => Some(stroke_svg(
            r#"<path d="M14 4.5h5.5V10M19.5 4.5l-8 8M17 13.5v4a2 2 0 0 1-2 2H6.5a2 2 0 0 1-2-2V9a2 2 0 0 1 2-2h4"/>"#,
        )),
        "icons/alert.svg" => Some(stroke_svg(
            r#"<circle cx="12" cy="12" r="9"/><path d="M12 8v4.5M12 16.2h.01"/>"#,
        )),
        _ => None,
    }
}

pub struct LiveTransAssets;

impl AssetSource for LiveTransAssets {
    fn load(&self, path: &str) -> Result<Option<Cow<'static, [u8]>>> {
        Ok(resolve_asset(path).map(Cow::Owned))
    }

    fn list(&self, _path: &str) -> Result<Vec<SharedString>> {
        Ok(Vec::new())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn core_svg_assets_load_as_valid_svg() {
        for key in [
            "brand/back.svg",
            "brand/front.svg",
            "brand/wave.svg",
            "icons/overview.svg",
            "icons/audio.svg",
            "icons/mic.svg",
            "icons/translate.svg",
            "icons/subtitles.svg",
            "icons/history.svg",
            "icons/settings.svg",
            "icons/play.svg",
            "icons/pause.svg",
            "icons/stop.svg",
            "icons/eye.svg",
            "icons/eye_off.svg",
            "icons/lock.svg",
            "icons/unlock.svg",
        ] {
            let bytes = LiveTransAssets.load(key).unwrap().expect(key);
            let text = std::str::from_utf8(&bytes).unwrap();
            assert!(text.starts_with("<svg ") && text.ends_with("</svg>"), "{key}");
        }
    }
}
