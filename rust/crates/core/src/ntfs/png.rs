//! D1 compatibility for contiguous PNG files in unallocated NTFS clusters.
//! Structural checks only. No decoder or fragmented image reconstruction.
use super::*;
const MAGIC: &[u8; 8] = b"\x89PNG\r\n\x1a\n";

fn validate(
    r: &mut Reader<'_>,
    area: Window,
    at: u64,
    available: u64,
    budget: &mut u64,
) -> Result<Option<u64>> {
    let mut p = 8;
    let mut idat = false;
    let mut body = vec![];
    for _ in 0..8192 {
        if p + 12 > available {
            break;
        }
        let mut h = [0; 8];
        r.read(area, at + p, &mut h)?;
        let n = u32::from_be_bytes(h[..4].try_into().unwrap()) as u64;
        let kind = &h[4..];
        if p + n + 12 > available
            || p + n + 12 > 64 << 20
            || !kind.iter().all(u8::is_ascii_alphabetic)
            || (p == 8) != (kind == b"IHDR")
            || (kind == b"IHDR" && n != 13)
        {
            break;
        }
        *budget = budget.checked_sub(n + 12).ok_or(Error::Limit)?;
        body.resize((n + 4) as usize, 0);
        for (i, b) in body.chunks_mut(1 << 20).enumerate() {
            r.read(area, at + p + 8 + (i << 20) as u64, b)?
        }
        let mut sum = crc32fast::Hasher::new();
        sum.update(kind);
        sum.update(&body[..n as usize]);
        if sum.finalize().to_be_bytes() != body[n as usize..] {
            break;
        }
        p += n + 12;
        match kind {
            b"IHDR"
                if body[..4] == [0; 4]
                    || body[4..8] == [0; 4]
                    || body[10..12] != [0; 2]
                    || body[12] > 1 =>
            {
                break;
            }
            b"IDAT" => idat |= n > 0,
            b"IEND" => return Ok((idat && n == 0).then_some(p)),
            _ => {}
        }
    }
    Ok(None)
}

pub(super) fn scan(r: &mut Reader<'_>, table: &Table, cat: &mut Catalog) -> Result<()> {
    let area = cat.volume.area;
    let mut buf = vec![0; (1 << 20) + 7];
    let mut budget = 1u64 << 30;
    let stop = r.cancelled;
    for run in table.bits.free_runs(area.start()..table.bits.end(), stop) {
        let span = run?;
        let mut start = span.start;
        while start + 8 <= span.end {
            let n = (span.end - start).min(buf.len() as u64) as usize;
            r.read(area, start - area.start(), &mut buf[..n])?;
            let mut i = 0;
            while let Some(delta) = buf[i..n - 7].iter().position(|&b| b == MAGIC[0]) {
                let offset = i + delta;
                i = offset + 1;
                if &buf[offset..offset + 8] != MAGIC {
                    continue;
                }
                let at = start + offset as u64;
                budget = budget.checked_sub(8).ok_or(Error::Limit)?;
                if let Some(size) =
                    validate(r, area, at - area.start(), span.end - at, &mut budget)?
                {
                    let mut f = File::new("png_carving", size);
                    f.evidence = "content_only";
                    f.observed = Some(format!("/Carved/PNG/{at}.png"));
                    f.extents.push(Extent {
                        file_offset: 0,
                        image_offset: Some(at),
                        length: size,
                    });
                    f.sha256 = Some(f.copy(r, area, |_| Ok(()))?);
                    cat.add(f)?;
                }
            }
            start += (n - 7) as u64;
        }
    }
    Ok(())
}
