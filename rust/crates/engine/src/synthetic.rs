//! Fixed D3 stress inputs. No access to the comparison engine's image or tools.
//! The separate Python reference produces the same logical records in order.
use crate::Candidate;

pub const SEED: u64 = 20_261_216;

pub fn candidate(index: u32) -> Candidate {
    let mixed = (u64::from(index) * 1_664_525 + 1_013_904_223 + SEED) as u32;
    let label = ["中文", "文書", "Книга", "résumé", "Report", "문서"][(mixed % 6) as usize];
    let folder = if index.is_multiple_of(103) {
        "目录".repeat(60)
    } else {
        format!("group-{:02}", index % 89)
    };
    let path =
        (!index.is_multiple_of(37)).then(|| format!("/{folder}/{label}-{:04}.txt", mixed % 5000));
    Candidate {
        id: format!("{index:064x}"),
        inode: format!("synthetic-{index}"),
        raw: path.as_deref().unwrap_or("?").as_bytes().to_vec(),
        path,
        size: u64::from(mixed % 8192),
        mtime: i64::from(mixed),
        crtime: i64::from(index),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use sha2::{Digest, Sha256};
    use shihui_core::hex;

    #[test]
    fn reproduce_independent_d3_corpus() {
        let mut stream = Sha256::new();
        for (from, to, expected) in [
            (
                0,
                100_000,
                "0e29eb8f84cf82d6c30c927911fe0027167e885686e9f718b8cc36707b2e769e",
            ),
            (
                100_000,
                1_000_000,
                "4c816c2d83e58885a412d934c829d63096b79909b3638df894e9e6f1b91de9ea",
            ),
        ] {
            for index in from..to {
                let c = candidate(index);
                stream.update(format!(
                    "{}|{}|{}\n",
                    c.id,
                    c.size,
                    c.path.unwrap_or_default()
                ));
            }
            assert_eq!(hex(&stream.clone().finalize()), expected);
        }
    }
}
