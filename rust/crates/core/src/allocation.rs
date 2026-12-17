//! Allocation bits refer to clusters relative to the volume, low bit first.
use crate::{Error, Result, Window};
use std::ops::Range;

pub struct Allocation {
    pub(crate) area: Window,
    pub(crate) cluster: u64,
    bits: Vec<u8>,
}

pub fn bitmap_capacity(clusters: u64) -> Result<usize> {
    match clusters.div_ceil(64) * 8 {
        0 => Err(Error::InvalidVolume),
        bytes if bytes > 64 << 20 => Err(Error::Limit),
        bytes => Ok(bytes as usize),
    }
}

impl Allocation {
    pub fn new(area: Window, cluster: u64, bits: Vec<u8>) -> Result<Self> {
        if !(512..=524288).contains(&cluster)
            || !cluster.is_power_of_two()
            || !area.length().is_multiple_of(cluster)
        {
            return Err(Error::InvalidVolume);
        }
        let clusters = area.length() / cluster;
        let max = bitmap_capacity(clusters)?;
        if !(clusters.div_ceil(8) as usize..=max).contains(&bits.len()) {
            return Err(Error::InvalidVolume);
        }
        Ok(Self {
            area,
            cluster,
            bits,
        })
    }

    pub fn end(&self) -> u64 {
        self.area.start() + self.area.length()
    }

    pub fn free_bytes(&self) -> u64 {
        let count = (self.area.length() / self.cluster) as usize;
        let mut used = self.bits[..count / 8]
            .iter()
            .map(|x| x.count_ones() as usize)
            .sum::<usize>();
        if !count.is_multiple_of(8) {
            used += (self.bits[count / 8] & ((1 << (count % 8)) - 1)).count_ones() as usize;
        }
        (count - used) as u64 * self.cluster
    }

    /// A damaged sector excludes its entire cluster, including fragment searches.
    pub fn exclude(&mut self, gap: Range<u64>) {
        let origin = self.area.start();
        if gap.start >= gap.end || gap.start >= self.end() || gap.end <= origin {
            return;
        }
        let first = gap.start.saturating_sub(origin) / self.cluster;
        let last = (gap.end.min(self.end()) - origin).div_ceil(self.cluster);
        for i in first..last {
            self.bits[i as usize / 8] |= 1 << (i % 8);
        }
    }

    /// Clip both the bit walk and the returned byte ranges. In particular a
    /// fragment query must not rescan a large volume from cluster zero.
    pub fn free_runs<'a>(
        &'a self,
        range: Range<u64>,
        stop: &'a dyn Fn() -> bool,
    ) -> impl Iterator<Item = Result<Range<u64>>> + 'a {
        let origin = self.area.start();
        let start = range.start.max(origin);
        let end = range.end.min(self.end());
        let mut index = (start - origin) / self.cluster;
        let count = (end.saturating_sub(origin)).div_ceil(self.cluster);
        std::iter::from_fn(move || {
            let mut run = None;
            while index < count && start < end {
                if index.is_multiple_of(4096) && stop() {
                    index = count;
                    return Some(Err(Error::Cancelled));
                }
                let byte = self.bits[(index / 8) as usize];
                let used = byte & (1 << (index % 8)) != 0;
                let at = origin + index * self.cluster;
                index += if index.is_multiple_of(8) && matches!(byte, 0 | 255) {
                    8
                } else {
                    1
                };
                if used {
                    if let Some(first) = run {
                        return Some(Ok(first..at));
                    }
                } else {
                    run.get_or_insert(at.max(start));
                }
            }
            run.map(|first| Ok(first..end))
        })
    }
}
