//! P4 stage timer. The external harness verifies source digests before and
//! after each group. The R10 JPEG control uses only allocation and signatures.
use shihui_core::{
    Error, Reader, Result, Source,
    carve::{self, ALL, Index, Kind, Settings},
    fat, inspect,
};
use shihui_platform::{Image, Output};
use std::{io::Write, path::Path, time::Instant};

struct Count(Image, u64);
impl Source for Count {
    fn size(&self) -> u64 {
        self.0.size()
    }
    fn read_at(&mut self, at: u64, dst: &mut [u8]) -> Result<usize> {
        self.1 += dst.len() as u64;
        self.0.read_at(at, dst)
    }
}

fn main() {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let [image, offset, fragments, threads, rest @ ..] = args.as_slice() else {
        panic!("IMAGE OFFSET 0|1|guided THREADS or IMAGE OFFSET jpeg THREADS NEW_DIR")
    };
    let dest = match (fragments.as_str(), rest) {
        ("jpeg", [path]) => Some(Output::prepare(Path::new(path)).unwrap()),
        ("0" | "1" | "guided", []) => None,
        _ => panic!("invalid measurement arguments"),
    };
    let o = Settings {
        formats: if dest.is_some() { &[Kind::Jpeg] } else { &ALL },
        threads: threads.parse().unwrap(),
        reassemble: fragments != "0",
        limit: 10000,
    };
    let now = Instant::now();
    let mut source = Count(Image::open(Path::new(image)).unwrap(), 0);
    let open = now.elapsed().as_secs_f64();
    let mut reader = Reader::new(&mut source, &|| false).unwrap();
    let parts = inspect(&mut reader, 512, Some(offset.parse().unwrap())).unwrap();
    assert_eq!(parts.len(), 1);
    let map = carve::allocation(&mut reader, &parts[0]).unwrap();
    let mut index = Index::default();
    if fragments == "guided" {
        let mut catalog = fat::Catalog::quick_with_lengths(
            &mut reader,
            parts[0].clone(),
            fat::Limits {
                directories: 1_000_000,
                candidates: o.limit as u64,
            },
            true,
        )
        .unwrap();
        index.set_deleted_lengths(catalog.take_deleted_lengths());
    }
    let bitmap = now.elapsed().as_secs_f64();
    let metadata = source.1;
    let mut progress = vec![];
    index
        .scan(
            &mut Reader::new(&mut source, &|| false).unwrap(),
            &map,
            o.formats,
            |n| {
                progress.push((n.signature_bytes, now.elapsed().as_secs_f64()));
                Ok(())
            },
        )
        .unwrap();
    let scan = now.elapsed().as_secs_f64();
    let basic = source.1 - metadata;
    let report = index.validate(&mut source, &map, &o, &|| false).unwrap();
    source.0.recheck().unwrap();
    let seconds = now.elapsed().as_secs_f64();
    assert_eq!(basic, report.signature_bytes);
    assert_eq!(
        source.1 - metadata - basic,
        report
            .lanes
            .iter()
            .map(|s| s.validation_bytes + s.reconstruction_bytes)
            .sum::<u64>()
    );
    if let Some(dest) = dest {
        assert!(report.lanes.iter().all(|lane| lane.incomplete.is_none()));
        let dir = dest.create().unwrap();
        let mut results = Vec::new();
        let mut reader = Reader::new(&mut source, &|| false).unwrap();
        for (i, item) in report.candidates.iter().enumerate() {
            let name = format!("{i:06}.jpg");
            let mut file = dir.new_file(&name).unwrap();
            let hash = carve::extract(&mut reader, &map, item, |b| {
                file.write_all(b).map_err(|_| Error::Output)
            })
            .unwrap();
            file.sync_all().unwrap();
            results.push(serde_json::json!({
                "status":"exported_unverified", "recovery_method":"content_carving",
                "saved_path":name, "actual_size":item.size, "sha256":hash,
                "original_path":null, "carving":item
            }));
        }
        source.0.recheck().unwrap();
        serde_json::to_writer(
            dir.new_file("recovery.json").unwrap(),
            &serde_json::json!({"diagnostic":"jpeg_content_only", "status":"completed",
                "source_verification":"unchanged", "results":results}),
        )
        .unwrap();
    }
    println!(
        "{}",
        serde_json::json!({"seconds":seconds,"open_s":open,"bitmap_s":bitmap-open,
        "signature_s":scan-bitmap,"validation_wall_s":seconds-scan,"progress":progress,
        "metadata_bytes":metadata,"basic_bytes":basic,"total_requested":source.1,"report":report})
    );
}
