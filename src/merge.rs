//! Makes one pack out of several: they then take one of the game's few places for packs with cloth or fur.
//!
//! Every number in a pack is a hash of its items' names, never of the pack's, so what a save wears is found as
//! before. Models, textures and tables are taken over as they are; only the map of cloths, the lists and the
//! descriptions are made anew. `pack_model.py merge` of the Blender add-on does the same outside the game.
//!
//! The game keeps its packs open, so the player's request is written down (`merge.txt`) and carried out when the
//! mod is loaded the next time. The old packs are kept in `merged_from\<new pack>`.

use alloc::borrow::Cow;
use alloc::collections::BTreeMap;
use alloc::format;
use alloc::string::{String, ToString};
use alloc::vec::Vec;

use viper_rt::sys;

use crate::archive;
use crate::flat::{file_id, merge_pools, text, u32_at, u64_at, Archive, Entry, Kind, Res};

const LIST: &str = "items.txt";
const REQUEST: &str = "merge.txt";
const KEPT: &str = "merged_from";
/// The type and the version of a map of cloths.
const MAP: (u32, u32) = (0x6E, 0x6A);
/// In a map: slots of a group, and bytes of a slot.
const GROUP: usize = 16;
const ROW: usize = 32;

const SETUP: &str = r#"<?xml version="1.0" encoding="utf-8" standalone="yes"?>
<SSetupData>
  <deviceName>@PACK@</deviceName>
  <datFile>content.xml</datFile>
  <timeStamp />
  <nameHash>@PACK@</nameHash>
  <contentChangeSets />
  <contentChangeSetGroups>
    <Item>
      <NameHash>GROUP_DEFAULT</NameHash>
      <ContentChangeSets>
        <Item>@PACK@_models</Item>
      </ContentChangeSets>
    </Item>
  </contentChangeSetGroups>
  <startupScript />
  <type>EXTRACONTENT_LEVEL_PACK</type>
  <order value="100" />
  <minorOrder value="0" />
  <dependencyPackHash />
  <requiredVersion />
  <subPackCount value="0" />
  <platformDataUnderRoot value="false" />
</SSetupData>
"#;
const CONTENT: &str = r#"<?xml version="1.0" encoding="utf-8" standalone="yes"?>
<CDataFileMgr__ContentDef>
  <contentSets />
  <includedSets />
  <includedChangesets>
    <Item>
      <loadPath>$(root)/changesets/models.meta</loadPath>
      <changesetIncludeFlags>kDefault</changesetIncludeFlags>
    </Item>
  </includedChangesets>
</CDataFileMgr__ContentDef>
"#;
const CHANGESET: &str = r#"<?xml version="1.0" encoding="utf-8" standalone="yes"?>
<CDataFileMgr__ContentChangeSetDef>
  <id>@PACK@_models</id>
  <registrationGroup />
  <fileList>
@FILES@  </fileList>
  <flags>Default</flags>
  <changesetIncludeFlags />
  <mapAddAtPhase value="0" />
  <mapRemoveAtPhase value="0" />
  <executionConditions>
    <activeChangesetConditions />
    <genericConditions />
  </executionConditions>
</CDataFileMgr__ContentChangeSetDef>
"#;

/// Model -> how many cloths and other things it has, and their numbers.
type Rows = BTreeMap<u64, (u32, Vec<u64>)>;

fn read_map(page: &[u8], rows: &mut Rows) -> Res<()> {
    let (groups, count) = (u32_at(page, 0x10)? as usize, u32_at(page, 0x14)?);
    let table = u64_at(page, 0x18)? as usize & 0xFFF_FFFF;
    let mut found = 0;
    for g in 0..groups.min(page.len() / GROUP) {
        let at = table + g * (GROUP + GROUP * ROW);
        for i in 0..GROUP {
            if page.get(at + i).is_none_or(|&b| b >= 0x80) {
                continue;
            }
            let slot = at + GROUP + ROW * i;
            let r = u64_at(page, slot + 24)? as usize & 0xFFF_FFFF;
            let n = u32_at(page, r)?;
            let ids = (0..((n & 7) + (n >> 3)) as usize).map(|k| u64_at(page, r + 4 + 8 * k)).collect::<Res<_>>()?;
            rows.insert(u64_at(page, slot)?, (n, ids));
            found += 1;
        }
    }
    if found == count { Ok(()) } else { Err("its map of cloths can't be read") }
}

fn build_map(rows: &Rows) -> Vec<u8> {
    let place = |k: u64, groups: usize| (k as u32 >> 7) as usize & (groups - 1);
    let mut groups = 4;
    // An empty slot ends the game's search, so no row may be outside its group.
    while (0..groups).any(|g| rows.keys().filter(|&&k| place(k, groups) == g).count() >= GROUP) {
        groups *= 2;
    }
    let mut page = alloc::vec![0u8; 0x60 + groups * (GROUP + GROUP * ROW)];
    let align = |p: &mut Vec<u8>| p.resize(p.len().next_multiple_of(16), 0);
    for g in 0..groups {
        let at = 0x60 + g * (GROUP + GROUP * ROW);
        page[at..at + GROUP].fill(0x80);
        for (i, (&k, (n, ids))) in rows.iter().filter(|r| place(*r.0, groups) == g).enumerate() {
            align(&mut page);
            let record = 0x5000_0000 | page.len() as u64;
            page.extend_from_slice(&n.to_le_bytes());
            ids.iter().for_each(|id| page.extend_from_slice(&id.to_le_bytes()));
            page[at + i] = k as u8 & 0x7F;
            let slot = at + GROUP + ROW * i;
            page[slot..slot + 8].copy_from_slice(&k.to_le_bytes());
            page[slot + 24..slot + 32].copy_from_slice(&record.to_le_bytes());
        }
    }
    align(&mut page);
    let end = 0x5000_0000 | page.len() as u64;
    page[8..16].copy_from_slice(&end.to_le_bytes());
    page[16..20].copy_from_slice(&(groups as u32).to_le_bytes());
    page[20..24].copy_from_slice(&(rows.len() as u32).to_le_bytes());
    page[24..32].copy_from_slice(&0x5000_0060u64.to_le_bytes());
    page.extend_from_slice(&[0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0]);
    page.extend_from_slice(&[0; 16]);
    page
}

/// One pack: its name, and its two files.
pub struct Source<'a> {
    pub name: &'a str,
    pub rpf: &'a [u8],
    pub ttpf: &'a [u8],
}

/// The two files of the new pack.
pub fn merge(new: &str, sources: &[Source<'_>]) -> Res<(Vec<u8>, Vec<u8>)> {
    let packs = sources.iter().map(|s| Archive::read(s.rpf)).collect::<Res<Vec<_>>>()?;
    let (mut models, mut parts) = (Vec::new(), Vec::new());
    let (mut rows, mut lines) = (Rows::new(), String::new());
    let mut known: Vec<u32> = Vec::new();
    let mut tables: [Vec<Entry>; 3] = Default::default();
    const TABLES: [&str; 3] = ["registry", "textures", "items"];
    for (s, pack) in sources.iter().zip(&packs) {
        let listed = archive::read(s.rpf)?;
        if listed.name != s.name {
            return Err("a pack was renamed");
        }
        for i in &listed.items {
            if known.contains(&i.hash) {
                return Err("an item is in two of the packs");
            }
            known.push(i.hash);
        }
        let list = pack.get(file_id(LIST)).ok_or("no list of items")?.unpack()?;
        let list = text(&list).ok_or("the list of items isn't text")?;
        list.lines().skip(1).for_each(|l| {
            lines += l;
            lines.push('\n');
        });
        let inner = |end: &str| pack.get(file_id(&format!("{}_{end}.rpf", s.name))).map(|e| &e.stored[..]);
        // The packs outlive this loop, and so what is in them.
        let models_of = inner("models").ok_or("a pack without models")?;
        models.extend(Archive::read(models_of)?.entries);
        if let Some(b) = inner("parts") {
            parts.extend(Archive::read(b)?.entries);
        }
        if let Some(b) = inner("cloth") {
            for e in Archive::read(b)?.entries {
                read_map(&e.unpack()?, &mut rows)?;
            }
        } else if listed.cloth {
            return Err("a pack without its map of cloths");
        }
        for (sort, out) in TABLES.iter().zip(&mut tables) {
            let before = out.len();
            for n in 1.. {
                let Some(e) = pack.get(file_id(&table_file(s.name, sort, n))) else { break };
                out.push(Entry { name: file_id(&table_file(new, sort, out.len() + 1)), ..e.clone() });
            }
            if out.len() == before {
                return Err("a pack without one of its tables");
            }
        }
    }
    let first = packs.first().ok_or("no packs")?;
    let wrap = |mut entries: Vec<Entry>, first_of: u64| {
        entries.sort_by_key(|e| e.name);
        Archive { count: first.count, block: first.block, entries }.write(first_of)
    };
    let mut names = Vec::new();
    let mut files = Vec::new();
    let mut nested = |end: &str, entries: Vec<Entry>| -> Res<()> {
        if !entries.is_empty() {
            let path = format!("{new}_{end}.rpf");
            names.push((format!("{new}:/{path}"), "RPF_FILE"));
            files.push(Entry::file(&path, Cow::Owned(wrap(entries, 0)?), false));
        }
        Ok(())
    };
    nested("models", models)?;
    nested("parts", parts)?;
    let cloth = !rows.is_empty();
    if cloth {
        nested("cloth", alloc::vec![Entry::resource(&format!("{new}_cloth_map"), MAP.0, MAP.1, &build_map(&rows))])?;
    }
    names.push((format!("viper_pool:/{new}"), "TILED_TEXTURE_FILE"));
    for (sort, out) in TABLES.iter().zip(tables) {
        let kind = if *sort == "items" { "CHARACTER_KITS" } else { "METAPED_ASSETS" };
        names.extend((1..=out.len()).map(|n| (format!("{new}:/{}", table_file(new, sort, n)), kind)));
        files.extend(out);
    }
    let list: String = names
        .iter()
        .map(|(n, t)| format!("    <Item>\n      <filename>{n}</filename>\n      <fileType>{t}</fileType>\n      <flags>Persistent</flags>\n      <contents>CONTENTS_DEFAULT</contents>\n    </Item>\n"))
        .collect();
    let plain = |s: String| Cow::Owned(s.into_bytes());
    files.push(Entry::file("setup2.xml", plain(SETUP.replace("@PACK@", new)), false));
    files.push(Entry::file("content.xml", plain(CONTENT.to_string()), false));
    files.push(Entry::file("changesets/models.meta", plain(CHANGESET.replace("@PACK@", new).replace("@FILES@", &list)), false));
    files.push(Entry::file(LIST, plain(format!("viper-pack\t1\t{new}{}\n{lines}\0", if cloth { "\tcloth" } else { "" })), true));
    let rpf = wrap(files, file_id(LIST))?;

    // What was written is read back before anything is put in its place.
    let check = Archive::read(&rpf)?;
    if archive::read(&rpf)?.items.len() != known.len() || check.entries.iter().any(|e| matches!(e.kind, Kind::Resource { .. })) {
        return Err("the new pack doesn't read back");
    }
    let pool = merge_pools(&sources.iter().map(|s| s.ttpf).collect::<Vec<_>>())?;
    Ok((rpf, pool))
}

/// `<pack>_items.zmt`, then `_items2` and on: a merged pack has the tables of each.
fn table_file(pack: &str, sort: &str, n: usize) -> String {
    if n == 1 { format!("{pack}_{sort}.zmt") } else { format!("{pack}_{sort}{n}.zmt") }
}

// --- The request -------------------------------------------------------------------------------------------

fn path(file: &str) -> sys::WidePath {
    sys::WidePath::join(&[&sys::exe_dir()], &format!("{}\\{file}", archive::DIR))
}

fn whole(file: &str) -> Result<Vec<u8>, String> {
    let size = sys::file_stamp(&path(file)).ok_or_else(|| format!("{file} isn't there"))?.0 as usize;
    sys::read_file(&path(file), size + 1).filter(|b| b.len() == size).ok_or_else(|| format!("{file} can't be read"))
}

/// A name no pack has, nor had.
fn free_name() -> String {
    (1..)
        .map(|n| if n == 1 { "merged".to_string() } else { format!("merged{n}") })
        .find(|n| [format!("{n}.rpf"), format!("{n}.ttpf"), format!("{KEPT}\\{n}")].iter().all(|f| sys::file_attributes(&path(f)).is_none()))
        .unwrap_or_default()
}

/// The packs that will become one at the next start.
pub fn asked() -> Option<Vec<String>> {
    let (_, _, packs) = request()?;
    Some(packs)
}

/// `(already written, new pack, old packs)`
fn request() -> Option<(bool, String, Vec<String>)> {
    let raw = sys::read_file(&path(REQUEST), 1 << 16)?;
    let mut words = core::str::from_utf8(&raw).ok()?.trim().split('\t').map(String::from);
    let ready = match words.next()?.as_str() {
        "ready" => true,
        "merge" => false,
        _ => return None,
    };
    let (new, packs) = (words.next()?, words.collect::<Vec<_>>());
    let good = |n: &String| (3..=13).contains(&n.len()) && n.bytes().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'_');
    (packs.len() > 1 && good(&new) && packs.iter().all(good)).then_some((ready, new, packs))
}

/// Writes down that these packs shall become one when the game is started again.
pub fn ask(packs: &[&str]) -> bool {
    packs.len() > 1 && sys::write_file_atomic(&path(REQUEST), format!("merge\t{}\t{}", free_name(), packs.join("\t")).as_bytes())
}

pub fn take_back() -> bool {
    // Once the new pack is written, the old ones are on their way out.
    request().is_none_or(|r| !r.0) && sys::delete_file(&path(REQUEST))
}

/// Carries a request out. Called before the packs are looked for; the message is for the player.
pub fn carry_out() -> Option<Result<String, String>> {
    let (ready, new, packs) = request()?;
    let t = sys::now_ms();
    if !ready {
        if let Err(why) = write_new(&new, &packs) {
            for end in ["rpf", "ttpf"] {
                sys::delete_file(&path(&format!("{new}.{end}.new")));
            }
            sys::delete_file(&path(REQUEST));
            return Some(Err(why));
        }
        // From here on it goes on after a break, too.
        if !sys::write_file_atomic(&path(REQUEST), format!("ready\t{new}\t{}", packs.join("\t")).as_bytes()) {
            return Some(Err("the folder can't be written to".into()));
        }
    }
    let there = |f: &str| sys::file_attributes(&path(f)).is_some();
    let files = |n: &String| [format!("{n}.rpf"), format!("{n}.ttpf")];
    // The new pack's files must be there, each under one of its names, before an old one is moved.
    if files(&new).iter().any(|f| !there(f) && !there(&format!("{f}.new"))) {
        sys::delete_file(&path(REQUEST));
        return Some(Err("the new pack's files are gone".into()));
    }
    let made = sys::create_dir(&path(KEPT)) && sys::create_dir(&path(&format!("{KEPT}\\{new}")));
    let moved = made
        && packs.iter().flat_map(files).all(|f| !there(&f) || sys::rename_replace(&path(&f), &path(&format!("{KEPT}\\{new}\\{f}"))))
        && files(&new).iter().all(|f| !there(&format!("{f}.new")) || sys::rename_replace(&path(&format!("{f}.new")), &path(f)));
    if !moved {
        return Some(Err("the old packs couldn't be moved; it is tried again at the next start".into()));
    }
    sys::delete_file(&path(REQUEST));
    Some(Ok(format!("{} are {new}.rpf now ({} ms); the old files are in {KEPT}\\{new}", packs.join(", "), sys::now_ms().saturating_sub(t))))
}

fn write_new(new: &str, packs: &[String]) -> Result<(), String> {
    let mut read = Vec::new();
    for p in packs {
        read.push((whole(&format!("{p}.rpf"))?, whole(&format!("{p}.ttpf"))?));
    }
    let sources: Vec<Source> = packs.iter().zip(&read).map(|(name, (rpf, ttpf))| Source { name, rpf, ttpf }).collect();
    let (rpf, ttpf) = merge(new, &sources)?;
    for (end, data) in [("rpf", rpf), ("ttpf", ttpf)] {
        let file = format!("{new}.{end}.new");
        let written = sys::File::create(&path(&file)).is_some_and(|mut f| {
            let ok = f.write(&data);
            f.flush();
            ok
        });
        if !written || sys::file_stamp(&path(&file)).map(|s| s.0) != Some(data.len() as u64) {
            return Err(format!("{file} can't be written"));
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    extern crate std;
    use super::*;

    #[test]
    fn a_map_of_cloths_reads_back() {
        let mut rows = Rows::new();
        for k in 0..40u64 {
            rows.insert(k.wrapping_mul(0x9E37_79B9_7F4A_7C15), (1 | 1 << 3, alloc::vec![k, k + 1]));
        }
        let mut got = Rows::new();
        read_map(&build_map(&rows), &mut got).unwrap();
        assert_eq!(got, rows);
    }

    /// With real packs: MERGE_OUT=<new.rpf> MERGE_PACKS=<a.rpf;b.rpf>; the result is compared by pack_model.py.
    #[test]
    fn merges_real_packs() {
        let (Ok(out), Ok(packs)) = (std::env::var("MERGE_OUT"), std::env::var("MERGE_PACKS")) else { return };
        let stem = |p: &str| p.rsplit(['/', '\\']).next().unwrap().trim_end_matches(".rpf").to_string();
        let read: Vec<_> = packs
            .split(';')
            .map(|p| (stem(p), std::fs::read(p).unwrap(), std::fs::read(p.replace(".rpf", ".ttpf")).unwrap()))
            .collect();
        for (name, rpf, _) in &read {
            // Read and written again, a pack is the same to the byte.
            let a = Archive::read(rpf).unwrap();
            assert!(a.write(file_id(LIST)).unwrap() == *rpf, "{name}");
        }
        for (_, _, ttpf) in &read {
            assert!(merge_pools(&[ttpf]).unwrap() == *ttpf);
        }
        let sources: Vec<Source> = read.iter().map(|(name, rpf, ttpf)| Source { name, rpf, ttpf }).collect();
        let (rpf, ttpf) = merge(&stem(&out), &sources).unwrap();
        std::fs::write(&out, rpf).unwrap();
        std::fs::write(out.replace(".rpf", ".ttpf"), ttpf).unwrap();
        assert!(merge("twice", &[Source { ..sources_first(&sources) }, sources_first(&sources)]).is_err());
    }

    fn sources_first<'a>(s: &[Source<'a>]) -> Source<'a> {
        Source { name: s[0].name, rpf: s[0].rpf, ttpf: s[0].ttpf }
    }
}
