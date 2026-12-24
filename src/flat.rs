//! Our packs' files as such: the flat, unencrypted archive that `tools/rpf9_flat.py` writes, read into its
//! entries and written again, and the texture pool of `tools/ttpf_build.py`. For merging packs: what is in an
//! entry is taken over as it is, still compressed.

use alloc::borrow::Cow;
use alloc::string::String;
use alloc::vec::Vec;

pub type Res<T> = Result<T, &'static str>;

const COL_NAME: u64 = 0x73BC_B72D_CE74_F11F;
const COL_RESOURCE: u64 = 0xBA18_0AFB_232D_1B4B;
const COL_CHUNKS: u64 = 0xE0C1_2D7A_5D48_84C5;
const COL_FILE: u64 = 0x33F7_0DFA_F2C5_0989;
const COL_NAME32: u64 = 0xB707_6B62_45D3_5FB5;
/// Every column we write, in this order, with the size of its cells.
const COLS: [(u64, usize); 5] = [(COL_NAME, 8), (COL_RESOURCE, 20), (COL_CHUNKS, 8), (COL_FILE, 24), (COL_NAME32, 4)];
const CHUNK: usize = 0x1_0000;
const PAGE: usize = 0x1000;
const CUT: &str = "the file is cut short or damaged";
const OTHER: &str = "not laid out as our packs are";

pub fn u16_at(b: &[u8], at: usize) -> Res<usize> {
    b.get(at..at + 2).map(|x| u16::from_le_bytes([x[0], x[1]]) as usize).ok_or(CUT)
}
pub fn u32_at(b: &[u8], at: usize) -> Res<u32> {
    b.get(at..at + 4).map(|x| u32::from_le_bytes([x[0], x[1], x[2], x[3]])).ok_or(CUT)
}
pub fn u64_at(b: &[u8], at: usize) -> Res<u64> {
    Ok(u64::from(u32_at(b, at)?) | u64::from(u32_at(b, at + 4)?) << 32)
}
fn put(b: &mut [u8], at: usize, v: &[u8]) {
    b[at..at + v.len()].copy_from_slice(v);
}
fn pad(b: &mut Vec<u8>, to: usize) {
    b.resize(b.len().next_multiple_of(to), 0);
}

/// The game's 32-bit name of a thing, in lower case.
pub const fn joaat32(s: &str) -> u32 {
    let b = s.as_bytes();
    let mut h: u32 = 0;
    let mut i = 0;
    while i < b.len() {
        let mut c = b[i];
        if c >= b'A' && c <= b'Z' {
            c += 32;
        }
        h = h.wrapping_add(c as u32);
        h = h.wrapping_add(h << 10);
        h ^= h >> 6;
        i += 1;
    }
    h = h.wrapping_add(h << 3);
    h ^= h >> 11;
    h = h.wrapping_add(h << 15);
    h
}

/// The 64-bit name of a file: MurmurHash3 x64-128 (seed 0) of it in lower case, the low half.
pub fn asset_id(name: &str) -> u64 {
    const C1: u64 = 0x87C3_7B91_1142_53D5;
    const C2: u64 = 0x4CF5_AD43_2745_937F;
    fn mix(mut k: u64) -> u64 {
        k = (k ^ k >> 33).wrapping_mul(0xFF51_AFD7_ED55_8CCD);
        k = (k ^ k >> 33).wrapping_mul(0xC4CE_B9FE_1A85_EC53);
        k ^ k >> 33
    }
    let part = |b: &[u8]| b.iter().rev().fold(0u64, |v, &c| v << 8 | u64::from(c));
    let first = |k: u64| k.wrapping_mul(C1).rotate_left(31).wrapping_mul(C2);
    let second = |k: u64| k.wrapping_mul(C2).rotate_left(33).wrapping_mul(C1);
    let name = name.to_ascii_lowercase();
    let (mut a, mut b) = (0u64, 0u64);
    for block in name.as_bytes().chunks(16) {
        let (lo, hi) = block.split_at(block.len().min(8));
        a ^= first(part(lo));
        if block.len() < 16 {
            b ^= second(part(hi));
            break;
        }
        a = a.rotate_left(27).wrapping_add(b).wrapping_mul(5).wrapping_add(0x52DC_E729);
        b ^= second(part(hi));
        b = b.rotate_left(31).wrapping_add(a).wrapping_mul(5).wrapping_add(0x3849_5AB5);
    }
    let n = name.len() as u64;
    a ^= n;
    b ^= n;
    a = a.wrapping_add(b);
    b = b.wrapping_add(a);
    (a, b) = (mix(a), mix(b));
    a.wrapping_add(b)
}

/// The number and the type of a file inside an archive: the game knows some endings as numbers.
fn file_name(path: &str) -> (&str, u64) {
    match path.rsplit_once('.') {
        Some((stem, "rpf")) => (stem, 0),
        Some((stem, "zmt")) => (stem, 0x0B),
        _ => (path, 0xFF),
    }
}

pub fn file_id(path: &str) -> u64 {
    asset_id(file_name(path).0)
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Kind {
    /// Sizes and version, and the resource's type.
    Resource { w0: u32, w1: u32, kind: u32 },
    /// The type of its ending, and the size unpacked.
    File { ending: u64, size: u64 },
}

/// One entry, its data as it is stored.
#[derive(Clone, PartialEq, Debug)]
pub struct Entry<'a> {
    pub name: u64,
    pub name32: Option<u32>,
    pub kind: Kind,
    /// How the chunks are packed; none for an archive in an archive.
    pub words: Vec<u64>,
    pub stored: Cow<'a, [u8]>,
}

impl<'a> Entry<'a> {
    /// A plain file; `plain` leaves it unpacked, for the mod to read.
    pub fn file(path: &str, data: Cow<'a, [u8]>, plain: bool) -> Self {
        let (stem, ending) = file_name(path);
        let kind = Kind::File { ending, size: data.len() as u64 };
        let name = asset_id(stem);
        if ending == 0 {
            return Entry { name, name32: None, kind, words: Vec::new(), stored: data };
        }
        let (mut words, mut stored) = (Vec::new(), Vec::new());
        for raw in data.chunks(CHUNK) {
            let packed = miniz_oxide::deflate::compress_to_vec_zlib(raw, 9);
            let (codec, part) = if packed.len() < raw.len() && !plain { (3u64, &packed[..]) } else { (0, raw) };
            // A full chunk is written as 0.
            let small = |n: usize| (n as u64).wrapping_neg() & 0xFFFF;
            words.push(codec << 60 | ((stored.len() >> 4) as u64) << 32 | small(part.len()) << 16 | small(raw.len()));
            stored.extend_from_slice(part);
            pad(&mut stored, 16);
        }
        Entry { name, name32: Some(joaat32(stem)), kind, words, stored: Cow::Owned(stored) }
    }

    /// A resource of one segment that its store finds by the 32-bit name.
    pub fn resource(name: &str, kind: u32, version: u32, segment: &[u8]) -> Self {
        let (whole, rest) = segment.split_at(segment.len() & !(CHUNK - 1));
        let (mut words, mut stored) = (Vec::new(), alloc::vec![0u8; 16]);
        for part in [whole, rest].into_iter().filter(|p| !p.is_empty()) {
            let packed = miniz_oxide::deflate::compress_to_vec_zlib(part, 9);
            let room = packed.len().next_multiple_of(16);
            words.push(3u64 << 62 | ((room - packed.len()) as u64) << 58 | ((room >> 4) as u64) << 32 | (part.len() >> 4) as u64);
            stored.extend_from_slice(&packed);
            pad(&mut stored, 16);
        }
        let kind = Kind::Resource { w0: segment.len() as u32 | version >> 4, w1: version & 15, kind };
        Entry { name: asset_id(name), name32: Some(joaat32(name)), kind, words, stored: Cow::Owned(stored) }
    }

    /// What is in it, unpacked (of a resource: both segments).
    pub fn unpack(&self) -> Res<Vec<u8>> {
        let mut out = Vec::new();
        let mut at = 16usize;
        for &w in &self.words {
            let (packed, from, stored, size) = match self.kind {
                Kind::Resource { .. } => {
                    let from = at;
                    at += (w >> 32 & 0x3FF_FFFF) as usize * 16;
                    (w >> 62 == 3, from, at - from - (w >> 58 & 15) as usize, (w & 0xFFF_FFFF) as usize * 16)
                }
                Kind::File { .. } => {
                    let small = |v: u64| CHUNK - (v & 0xFFFF) as usize;
                    (w >> 60 == 3, (w >> 32 & 0xFFF_FFFF) as usize * 16, small(w >> 16), small(w))
                }
            };
            let part = self.stored.get(from..from + stored).ok_or(CUT)?;
            if packed {
                let raw = miniz_oxide::inflate::decompress_to_vec_zlib_with_limit(part, size).map_err(|_| CUT)?;
                out.extend_from_slice(&raw);
            } else {
                out.extend_from_slice(part);
            }
        }
        Ok(out)
    }
}

/// An archive: a block that is the same in every pack, and the entries.
pub struct Archive<'a> {
    pub count: usize,
    pub block: &'a [u8],
    pub entries: Vec<Entry<'a>>,
}

impl<'a> Archive<'a> {
    pub fn read(b: &'a [u8]) -> Res<Self> {
        if b.get(..4) != Some(b"9FPR") || b.get(0x2E) != Some(&0) || u16_at(b, 0x22)? != 0 {
            return Err(OTHER);
        }
        let (count, cols, rows, wide) = (u16_at(b, 0x1A)?, u16_at(b, 0x20)?, u32_at(b, 0x24)? as usize, b[0x2C] as usize);
        if !matches!(wide, 1 | 2 | 4) || cols > 16 || rows > 1 << 20 {
            return Err(OTHER);
        }
        let end = 0x40 + (count * 8).next_multiple_of(16) + u32_at(b, 0x1C)? as usize;
        let table = end.next_multiple_of(16);
        let index = table + cols * 24;
        let cells = (index + rows * cols * wide).next_multiple_of(8);
        let find = |row: usize, col: u64| -> Res<Option<usize>> {
            for j in 0..cols {
                let t = table + j * 24;
                if u64_at(b, t)? != col {
                    continue;
                }
                let at = index + (row * cols + j) * wide;
                let raw = b.get(at..at + wide).ok_or(CUT)?;
                if raw.iter().all(|&x| x == 0xFF) {
                    return Ok(None);
                }
                let n = raw.iter().rev().fold(0usize, |v, &c| v << 8 | c as usize);
                return Ok(Some(cells + u32_at(b, t + 12)? as usize + n * u16_at(b, t + 16)?));
            }
            Ok(None)
        };
        let mut entries = Vec::with_capacity(rows);
        for row in 0..rows {
            let name = u64_at(b, find(row, COL_NAME)?.ok_or(OTHER)?)?;
            let name32 = find(row, COL_NAME32)?.map(|at| u32_at(b, at)).transpose()?;
            let (kind, from, size) = if let Some(at) = find(row, COL_RESOURCE)? {
                let w = |i: usize| u32_at(b, at + 4 * i);
                (Kind::Resource { w0: w(0)?, w1: w(1)?, kind: w(4)? }, w(3)? as usize * 16, w(2)? as usize * 16)
            } else {
                let at = find(row, COL_FILE)?.ok_or(OTHER)?;
                let place = u64_at(b, at)?;
                let kind = Kind::File { ending: place >> 40, size: u64_at(b, at + 16)? };
                (kind, (place & 0xFF_FFFF_FFFF) as usize * 16, u64_at(b, at + 8)? as usize * 16)
            };
            let mut words = Vec::new();
            if let Some(at) = find(row, COL_CHUNKS)? {
                let from = at + u32_at(b, at)? as usize;
                for i in 0..u16_at(b, at + 4)? {
                    words.push(u64_at(b, from + 8 * i)?);
                }
            }
            let stored = Cow::Borrowed(b.get(from..from.checked_add(size).ok_or(CUT)?).ok_or(CUT)?);
            entries.push(Entry { name, name32, kind, words, stored });
        }
        Ok(Archive { count, block: b.get(0x40..end).ok_or(CUT)?, entries })
    }

    pub fn get(&self, name: u64) -> Option<&Entry<'a>> {
        self.entries.iter().find(|e| e.name == name)
    }

    /// The whole archive; the entry called `first` lies right behind the table.
    pub fn write(&self, first: u64) -> Res<Vec<u8>> {
        let rows = self.entries.len();
        let wide = if rows <= 0xFE { 1 } else if rows <= 0xFFFE { 2 } else { 4 };
        let mut names: Vec<u64> = self.entries.iter().map(|e| e.name).collect();
        names.sort_unstable();
        if names.windows(2).any(|w| w[0] == w[1]) {
            return Err("two files with one name");
        }
        let has = |e: &Entry, col: u64| match col {
            COL_NAME => true,
            COL_RESOURCE => matches!(e.kind, Kind::Resource { .. }),
            COL_FILE => matches!(e.kind, Kind::File { .. }),
            COL_CHUNKS => !e.words.is_empty(),
            _ => e.name32.is_some(),
        };
        let cols: Vec<(u64, usize)> = COLS.into_iter().filter(|c| self.entries.iter().any(|e| has(e, c.0))).collect();
        let end = 0x40 + self.block.len();
        let table = end.next_multiple_of(16);
        let index = table + cols.len() * 24;
        let cells = (index + rows * cols.len() * wide).next_multiple_of(8);

        // The cells of each column, then the chunks of each entry. Places of data are filled in below.
        let mut blob = Vec::new();
        let mut starts = Vec::new();
        let (mut place, mut chunks) = (alloc::vec![0usize; rows], Vec::new());
        for &(col, _) in &cols {
            starts.push(blob.len());
            for (i, e) in self.entries.iter().enumerate().filter(|(_, e)| has(e, col)) {
                match (col, e.kind) {
                    (COL_NAME, _) => blob.extend_from_slice(&e.name.to_le_bytes()),
                    (COL_NAME32, _) => blob.extend_from_slice(&e.name32.unwrap_or(0).to_le_bytes()),
                    (COL_CHUNKS, kind) => {
                        chunks.push((i, blob.len()));
                        blob.extend_from_slice(&[0; 4]);
                        blob.extend_from_slice(&(e.words.len() as u16).to_le_bytes());
                        blob.extend_from_slice(&[8, if matches!(kind, Kind::File { .. }) { 3 } else { 2 }]);
                    }
                    (_, Kind::Resource { w0, w1, kind }) => {
                        place[i] = blob.len();
                        for v in [w0, w1, (e.stored.len() / 16) as u32, 0, kind] {
                            blob.extend_from_slice(&v.to_le_bytes());
                        }
                    }
                    (_, Kind::File { ending, size }) => {
                        place[i] = blob.len();
                        for v in [ending << 40, e.stored.len().div_ceil(16) as u64, size] {
                            blob.extend_from_slice(&v.to_le_bytes());
                        }
                    }
                }
            }
        }
        for (i, cell) in chunks {
            pad(&mut blob, 8);
            let rel = (blob.len() - cell) as u32;
            put(&mut blob, cell, &rel.to_le_bytes());
            for w in &self.entries[i].words {
                blob.extend_from_slice(&w.to_le_bytes());
            }
        }
        let over = cells + blob.len();
        let size = over.next_multiple_of(8);
        let base = size.next_multiple_of(PAGE);

        let mut order: Vec<usize> = (0..rows).collect();
        order.sort_by_key(|&i| self.entries[i].name != first);
        let mut out = alloc::vec![0u8; base];
        for i in order {
            let e = &self.entries[i];
            // An archive in an archive begins on a page.
            pad(&mut out, if matches!(e.kind, Kind::File { ending: 0, .. }) { PAGE } else { 16 });
            let at = (out.len() >> 4) as u64;
            match e.kind {
                Kind::Resource { .. } => put(&mut blob, place[i] + 12, &u32::try_from(at).map_err(|_| "too big")?.to_le_bytes()),
                Kind::File { ending, .. } => put(&mut blob, place[i], &(ending << 40 | at).to_le_bytes()),
            }
            out.extend_from_slice(&e.stored);
            if !e.stored.len().is_multiple_of(16) {
                pad(&mut out, 16);
            }
        }

        put(&mut out, 0, b"9FPR");
        put(&mut out, 4, &(size as u32).to_le_bytes());
        put(&mut out, 8, &(over as u32).to_le_bytes());
        out[0x19] = 0x7A;
        put(&mut out, 0x1A, &(self.count as u16).to_le_bytes());
        put(&mut out, 0x1C, &((self.block.len() - (self.count * 8).next_multiple_of(16)) as u32).to_le_bytes());
        put(&mut out, 0x20, &(cols.len() as u16).to_le_bytes());
        put(&mut out, 0x24, &(rows as u32).to_le_bytes());
        out[0x2C] = wide as u8;
        out[0x2D] = 1;
        put(&mut out, 0x40, self.block);
        for (j, &(col, cell)) in cols.iter().enumerate() {
            let t = table + j * 24;
            let mut n = 0usize;
            for (r, e) in self.entries.iter().enumerate() {
                let own = has(e, col);
                let v = if own { n } else { usize::MAX };
                put(&mut out, index + (r * cols.len() + j) * wide, &v.to_le_bytes()[..wide]);
                n += usize::from(own);
            }
            put(&mut out, t, &col.to_le_bytes());
            put(&mut out, t + 8, &(n as u32).to_le_bytes());
            put(&mut out, t + 12, &(starts[j] as u32).to_le_bytes());
            put(&mut out, t + 16, &(cell as u16).to_le_bytes());
        }
        put(&mut out, cells, &blob);
        Ok(out)
    }
}

// --- Texture pools --------------------------------------------------------------------------------------

struct Texture<'a> {
    key: u64,
    size: [u8; 8],
    /// Its lists and its sum.
    sums: [&'a [u8]; 2],
    /// Where each chunk is in the texture, how it is stored, and that itself.
    chunks: Vec<(usize, u32, usize, &'a [u8])>,
    room: usize,
}

fn row(at: usize, place: usize, codec: u32, padding: usize) -> Res<[u8; 8]> {
    let file = u32::try_from(at >> 8).ok().filter(|v| v >> 24 == 0).ok_or("the textures are too big for one pack")?;
    let place16 = u32::try_from(place / 0x4000).ok().filter(|v| v >> 20 == 0).ok_or("the textures are too big for one pack")?;
    let a = file | codec << 24 | ((place % 0x4000 / PAGE) as u32) << 30;
    let mut out = [0; 8];
    put(&mut out, 0, &a.to_le_bytes());
    put(&mut out, 4, &(place16 | (padding as u32) << 20).to_le_bytes());
    Ok(out)
}

fn textures(b: &[u8]) -> Res<Vec<Texture<'_>>> {
    if b.get(..4) != Some(b"RDS5") {
        return Err("the .ttpf isn't a texture pool");
    }
    let rows = u32_at(b, 4)? as usize;
    if !(2..1 << 20).contains(&rows) {
        return Err(OTHER);
    }
    let mut at = Vec::with_capacity(rows);
    for i in 0..rows {
        let (a, v) = (u32_at(b, 0x10 + 8 * i)?, u32_at(b, 0x14 + 8 * i)?);
        at.push(((a as usize & 0xFF_FFFF) << 8, (v as usize & 0xF_FFFF) * 0x4000 + (a >> 30) as usize * PAGE, a >> 24 & 0x3F, (v >> 20) as usize));
    }
    let index = b.get(at[0].0..at[1].0).ok_or(CUT)?;
    if index.get(..4) != Some(b"ETPF") {
        return Err(OTHER);
    }
    let n = u32_at(index, 8)? as usize;
    let part = |from: usize, size: usize, i: usize| index.get(from + size * i..from + size * (i + 1)).ok_or(CUT);
    let mut out: Vec<(usize, Texture)> = Vec::new();
    for i in 0..n {
        let d = part(16, 16, i)?;
        let mut size = [0; 8];
        size.copy_from_slice(&d[..8]);
        let sums = [part(16 + 24 * n, 16, i)?, part(16 + 40 * n, 32, i)?];
        out.push((u64_at(d, 8)? as usize * PAGE, Texture { key: u64_at(index, 16 + 16 * n + 8 * i)?, size, sums, chunks: Vec::new(), room: 0 }));
    }
    out.sort_by_key(|t| t.0);
    let last = at[rows - 1].1;
    for i in 0..n {
        let (from, to) = (out[i].0, out.get(i + 1).map_or(last, |t| t.0));
        for (r, next) in at[1..].iter().zip(&at[2..]).filter(|(r, _)| (from..to).contains(&r.1)) {
            out[i].1.chunks.push((r.1 - from, r.2, r.3, b.get(r.0..next.0).ok_or(CUT)?));
        }
        out[i].1.room = to - from;
    }
    Ok(out.into_iter().map(|t| t.1).collect())
}

/// One pool with the textures of several.
pub fn merge_pools(pools: &[&[u8]]) -> Res<Vec<u8>> {
    let mut all = Vec::new();
    for p in pools {
        all.extend(textures(p)?);
    }
    all.sort_by_key(|t| t.key);
    if all.windows(2).any(|w| w[0].key == w[1].key) {
        return Err("two textures with one name");
    }
    let n = all.len();
    let index = (16 + 72 * n).next_multiple_of(PAGE);
    let mut head = Vec::with_capacity(index);
    head.extend_from_slice(b"ETPF");
    for v in [0x27A, n as u32, 16 * n as u32] {
        head.extend_from_slice(&v.to_le_bytes());
    }
    let mut at = index;
    for t in &all {
        head.extend_from_slice(&t.size);
        head.extend_from_slice(&((at / PAGE) as u64).to_le_bytes());
        at += t.room;
    }
    all.iter().for_each(|t| head.extend_from_slice(&t.key.to_le_bytes()));
    for k in 0..2 {
        all.iter().for_each(|t| head.extend_from_slice(t.sums[k]));
    }
    pad(&mut head, PAGE);
    let size = at;

    let entries = 2 + all.iter().map(|t| t.chunks.len()).sum::<usize>();
    let body = (0x10 + 8 * entries).next_multiple_of(0x100);
    let mut out = Vec::new();
    out.extend_from_slice(b"RDS5");
    out.extend_from_slice(&(entries as u32).to_le_bytes());
    out.extend_from_slice(&(size as u32).to_le_bytes());
    out.extend_from_slice(&[(size >> 32) as u8, 0, 0, 0x16]);
    let mut file = body;
    out.extend_from_slice(&row(file, 0, 0, 0)?);
    file += index;
    let (mut place, mut padding) = (index, 0);
    for t in &all {
        for c in &t.chunks {
            out.extend_from_slice(&row(file, place + c.0, c.1, c.2)?);
            file += c.3.len();
            padding = c.2;
        }
        place += t.room;
    }
    out.extend_from_slice(&row(file, size, 0x20, padding)?);
    out.resize(body, 0);
    out.extend_from_slice(&head);
    all.iter().flat_map(|t| &t.chunks).for_each(|c| out.extend_from_slice(c.3));
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn names_are_the_games() {
        // From tools/rpf9_pack.py; the last one is of a real pack's list.
        assert_eq!(asset_id("plaguemask_viper_000_hc_un_full"), 0xA187_2158_B0A9_E0CE);
        assert_eq!(asset_id("PLAGUEMASK_viper_000_hc_un_full"), 0xA187_2158_B0A9_E0CE);
    }

    #[test]
    fn what_is_written_reads_back() {
        let big: Vec<u8> = (0..150_000u32).map(|i| (i.wrapping_mul(i) % 251) as u8).collect();
        let entries = alloc::vec![
            Entry::file("items.txt", Cow::Borrowed(b"viper-pack\0"), true),
            Entry::file("x/big.zmt", Cow::Borrowed(&big), false),
            Entry::file("in.rpf", Cow::Borrowed(&big[..100]), false),
            Entry::resource("a_map", 0x6E, 0x6A, &big[..70_000 / 16 * 16]),
        ];
        let block = [7u8; 48];
        let made = Archive { count: 2, block: &block, entries }.write(file_id("items.txt")).unwrap();
        let read = Archive::read(&made).unwrap();
        assert_eq!((read.count, read.block, read.entries.len()), (2, &block[..], 4));
        assert_eq!(read.get(file_id("x/big.zmt")).unwrap().unpack().unwrap(), big);
        assert_eq!(read.get(asset_id("a_map")).unwrap().unpack().unwrap(), &big[..70_000 / 16 * 16]);
        assert_eq!(&read.get(file_id("in.rpf")).unwrap().stored[..100], &big[..100]);
        // The list lies right behind the table.
        let table = u32_at(&made, 4).unwrap() as usize;
        assert!(made[table.next_multiple_of(PAGE)..].starts_with(b"viper-pack\0"));
        assert!(Archive::read(&made[..made.len() / 2]).is_err());
    }
}

/// `Some` text of `bytes` up to its zero.
pub fn text(bytes: &[u8]) -> Option<String> {
    let end = bytes.iter().position(|&b| b == 0).unwrap_or(bytes.len());
    core::str::from_utf8(&bytes[..end]).ok().map(String::from)
}
