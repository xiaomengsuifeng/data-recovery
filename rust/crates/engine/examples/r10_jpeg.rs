//! Test fixture encoder. Defaults to the first R10 series' 80 x 72 RGB frame.
use image::{ExtendedColorType, codecs::jpeg::JpegEncoder};
use std::io::{self, Read};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let (w, h) = match std::env::args().skip(1).collect::<Vec<_>>().as_slice() {
        [] => (80, 72),
        [w, h] => (w.parse::<u32>()?, h.parse::<u32>()?),
        _ => return Err("expected width and height".into()),
    };
    if !(1..=4096).contains(&w) || !(1..=4096).contains(&h) {
        return Err("invalid dimensions".into());
    }
    let mut rgb = vec![0u8; (w * h * 3) as usize];
    io::stdin().read_exact(&mut rgb)?;
    JpegEncoder::new_with_quality(io::stdout().lock(), 85).encode(
        &rgb,
        w,
        h,
        ExtendedColorType::Rgb8,
    )?;
    Ok(())
}
