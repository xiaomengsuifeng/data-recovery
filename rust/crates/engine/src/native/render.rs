use image::{ImageFormat, ImageReader, Limits};
use serde_json::{Value, json};
use shihui_core::{Error, Result, carve, hex};
use std::io::Cursor;

fn picture(bytes: &[u8], format: ImageFormat) -> Result<Value> {
    let reader = || {
        let mut reader = ImageReader::with_format(Cursor::new(bytes), format);
        let mut limits = Limits::default();
        limits.max_image_width = Some(16384);
        limits.max_image_height = Some(16384);
        limits.max_alloc = Some(128 << 20);
        reader.limits(limits);
        reader
    };
    let (w, h) = reader()
        .into_dimensions()
        .map_err(|_| Error::InvalidRecord)?;
    if w == 0 || h == 0 || w > 16384 || h > 16384 || u64::from(w) * u64::from(h) > 16_000_000 {
        return Err(Error::Limit);
    }
    let img = reader().decode().map_err(|_| Error::InvalidRecord)?;
    let thumb = img.thumbnail(256, 256).to_rgba8();
    Ok(
        json!({"kind":"image","width":w,"height":h,"thumbnail_width":thumb.width(),
        "thumbnail_height":thumb.height(),"rgba_hex":hex(thumb.as_raw())}),
    )
}
pub(super) fn render(bytes: &[u8], stop: &dyn Fn() -> bool) -> Result<Value> {
    if stop() {
        return Err(Error::Cancelled);
    }
    let binary = |reason: Option<Error>| json!({"kind":"hex","hex":hex(&bytes[..bytes.len().min(4096)]),"reason":reason,"truncated":bytes.len()>4096});
    let decoded = if bytes.starts_with(b"\x89PNG\r\n\x1a\n") {
        picture(bytes, ImageFormat::Png)
    } else if bytes.starts_with(b"\xff\xd8") {
        picture(bytes, ImageFormat::Jpeg)
    } else if bytes.starts_with(b"GIF87a") || bytes.starts_with(b"GIF89a") {
        picture(bytes, ImageFormat::Gif)
    } else if bytes.starts_with(b"BM") && bytes.get(6..10) == Some(&[0; 4]) {
        picture(bytes, ImageFormat::Bmp)
    } else if bytes.starts_with(b"II*\0") || bytes.starts_with(b"MM\0*") {
        picture(bytes, ImageFormat::Tiff)
    } else if bytes.starts_with(b"RIFF") && bytes.get(8..12) == Some(b"WEBP") {
        picture(bytes, ImageFormat::WebP)
    } else if bytes.starts_with(b"PK\x03\x04") {
        carve::excerpt(bytes, stop).map(
            |(format, text)| json!({"kind":"office","format":format,"text":text,"excerpt":true}),
        )
    } else {
        let data = &bytes[..bytes.len().min(65536)];
        let text = match data {
            [0xff, 0xfe, ..] | [0xfe, 0xff, ..] => {
                let mut units = data[2..].as_chunks::<2>().0.iter().map(|b| {
                    if data[0] == 255 {
                        u16::from_le_bytes([b[0], b[1]])
                    } else {
                        u16::from_be_bytes([b[0], b[1]])
                    }
                });
                char::decode_utf16(&mut units)
                    .collect::<std::result::Result<String, _>>()
                    .ok()
            }
            _ => match std::str::from_utf8(data) {
                Ok(t) => Some(t.trim_start_matches('\u{feff}').to_owned()),
                Err(e) if e.error_len().is_none() && data.len() < bytes.len() => {
                    std::str::from_utf8(&data[..e.valid_up_to()])
                        .ok()
                        .map(str::to_owned)
                }
                _ => None,
            },
        };
        if let Some(text) = text
            && !text.chars().any(|c| c.is_control() && !c.is_whitespace())
        {
            return Ok(json!({"kind":"text","text":text,"truncated":data.len()!=bytes.len()}));
        }
        return Ok(binary(None));
    };
    match decoded {
        Ok(v) => Ok(v),
        Err(Error::Cancelled) => Err(Error::Cancelled),
        Err(e) => Ok(binary(Some(e))),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn bounds_and_malformed_inputs() {
        for data in [
            &b"\xff\xd8"[..],
            b"PK\x03\x04",
            b"\x89PNG\r\n\x1a\n",
            b"GIF89a\xff\xff\xff\xff",
            b"BM\0\0\0\0\0\0\0\0",
            b"II*\0\x00",
            b"MM\0*",
            b"RIFF\0\0\0\0WEBP",
            &[0; 6000],
        ] {
            let r = render(data, &|| false).unwrap();
            assert_eq!(r["kind"], "hex");
            assert!(r["hex"].as_str().unwrap().len() <= 8192);
        }
        assert_eq!(render(b"\xff\xfeA\0", &|| false).unwrap()["text"], "A");
        assert_eq!(render(b"BMP notes", &|| false).unwrap()["kind"], "text");
        assert_eq!(render(b"GIF89a", &|| true), Err(Error::Cancelled));
        assert_eq!(
            render(&vec![65; 70000], &|| false).unwrap()["truncated"],
            true
        );
    }

    #[test]
    fn thumbnail_is_bounded_and_only_the_first_frame_is_needed() {
        for format in [
            ImageFormat::Bmp,
            ImageFormat::Gif,
            ImageFormat::Tiff,
            ImageFormat::WebP,
        ] {
            let mut out = Cursor::new(Vec::new());
            image::RgbImage::from_pixel(512, 32, image::Rgb([0, 255, 0]))
                .write_to(&mut out, format)
                .unwrap();
            let value = render(out.get_ref(), &|| false).unwrap();
            assert_eq!(value["kind"], "image", "{format:?}");
            assert_eq!(value["thumbnail_width"], 256);
            assert_eq!(value["thumbnail_height"], 16);
            assert!(value["rgba_hex"].as_str().unwrap().starts_with("00ff00ff"));
        }
    }
}
