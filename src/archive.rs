//! What is in our own packs (`packs/<pack>.rpf`, made by the Blender add-on).
//!
//! Each pack holds a list of its items as plain text: uncompressed, right after the archive's table.
//! It is read from the file itself when the mod is loaded, long before the game opens the pack, as a
//! save may name an item. One tab-separated line each:
//!
//! ```text
//! viper-pack  1     <pack>     [cloth]
//! item        hash  base name  label  colour  style  model id  texture keys (,)  credit
//! ```

use alloc::string::{String, ToString};
use alloc::vec::Vec;

/// Our packs, in the game's folder.
pub const DIR: &str = "mods\\viper_custom_packs_loader\\packs";
/// How much of an archive is read: its table (a few KB) and the list.
pub const HEAD: usize = 1 << 20;
const PAGE: usize = 0x1000;

#[derive(Clone, Debug, PartialEq)]
pub struct Item {
    /// The piece in the game's catalogue: joaat of its base name.
    pub hash: u32,
    pub base: String,
    pub label: String,
    pub style: u32,
    pub model: u64,
    pub textures: Vec<u64>,
    /// Who made the model, and its licence.
    pub credit: String,
}

/// What the list says about a pack.
#[derive(Debug)]
pub struct Listed {
    pub name: String,
    /// It brings a map of simulated cloth, which the game reads only while it starts.
    pub cloth: bool,
    pub items: Vec<Item>,
}

/// The pack's list; `Err` says why the file can't be used.
pub fn read(head: &[u8]) -> Result<Listed, &'static str> {
    if head.get(..4) != Some(b"9FPR") {
        return Err("not an archive of this game");
    }
    let table = head.get(4..8).map_or(0, |b| u32::from_le_bytes([b[0], b[1], b[2], b[3]]) as usize);
    let list = head.get(table.next_multiple_of(PAGE)..).unwrap_or(&[]);
    if !list.starts_with(b"viper-pack\t") {
        return Err("no list of items: make it again with the current add-on");
    }
    // The archive goes on with zeros or other data after the text.
    let end = list.iter().position(|&b| b == 0).ok_or("the list of items has no end")?;
    let text = core::str::from_utf8(&list[..end]).map_err(|_| "the list of items isn't text")?;
    let mut lines = text.lines();
    let first: Vec<&str> = lines.next().unwrap_or("").split('\t').collect();
    let (name, cloth) = match first[..] {
        ["viper-pack", "1", name] => (name, false),
        ["viper-pack", "1", name, "cloth"] => (name, true),
        _ => return Err("made for another version of the mod"),
    };
    // The name becomes a device of the game, kept in 15-letter strings together with ":/".
    if !(3..=13).contains(&name.len()) || !name.bytes().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'_') {
        return Err("a bad pack name");
    }
    let items = lines.map(item).collect::<Option<Vec<_>>>().ok_or("a bad line in the list of items")?;
    if items.is_empty() {
        return Err("no items");
    }
    Ok(Listed { name: name.to_string(), cloth, items })
}

fn item(line: &str) -> Option<Item> {
    let w: Vec<&str> = line.split('\t').collect();
    let ["item", hash, base, label, _colour, style, model, textures, credit] = w[..] else { return None };
    Some(Item {
        hash: u32::from_str_radix(hash, 16).ok()?,
        base: base.to_string(),
        label: if label.trim().is_empty() { base } else { label }.to_string(),
        style: u32::from_str_radix(style, 16).ok()?,
        model: u64::from_str_radix(model, 16).ok()?,
        textures: textures.split(',').map(|t| u64::from_str_radix(t, 16).ok()).collect::<Option<_>>()?,
        credit: credit.to_string(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    const LIST: &str = "viper-pack\t1\tviper_masks\n\
        item\t04CA9DA5\tplaguemask_viper_000\tPlague mask\tFF102030\t44E21C90\tA1872158B0A9E0CE\t873406AA368B53CB,99E59A4BF2C72083\tby someone\n\
        item\tB5ABDCFD\tjokermask_viper_000\t\u{041C}\u{0430}\u{0441}\u{043A}\u{0430}\tFF102030\t44E21C90\t00000000000000AB\t0000000000000001\t\n";

    fn archive(list: &str) -> Vec<u8> {
        let mut b = alloc::vec![0u8; PAGE];
        b[..4].copy_from_slice(b"9FPR");
        b[4..8].copy_from_slice(&0x2D8u32.to_le_bytes());
        b.extend_from_slice(list.as_bytes());
        b.extend_from_slice(&[0, 0, 0x78, 0xDA, 0xFF]);
        b
    }

    #[test]
    fn reads_every_item() {
        let Listed { name, cloth, items } = read(&archive(LIST)).unwrap();
        assert_eq!((name.as_str(), cloth, items.len()), ("viper_masks", false, 2));
        assert_eq!((items[0].hash, items[0].label.as_str(), items[0].credit.as_str()), (0x04CA_9DA5, "Plague mask", "by someone"));
        assert_eq!((items[0].model, items[0].textures.len()), (0xA187_2158_B0A9_E0CE, 2));
        // Whoever shows it takes the base name if it can't draw the letters.
        assert_eq!((items[1].hash, items[1].base.as_str(), items[1].label.chars().count()), (0xB5AB_DCFD, "jokermask_viper_000", 5));
    }

    #[test]
    fn knows_a_pack_with_cloth() {
        let pack = read(&archive(&LIST.replace("viper_masks", "viper_masks\tcloth"))).unwrap();
        assert_eq!((pack.name.as_str(), pack.cloth, pack.items.len()), ("viper_masks", true, 2));
        assert!(read(&archive(&LIST.replace("viper_masks", "viper_masks\tfur"))).is_err());
    }

    #[test]
    fn refuses_what_it_does_not_know() {
        assert!(read(b"").is_err());
        assert!(read(b"9FPR").is_err());
        assert!(read(&archive("")).is_err());
        assert!(read(&archive(&LIST.replace("\t1\t", "\t2\t"))).is_err());
        assert!(read(&archive(&LIST.replace("viper_masks", "a_name_that_is_too_long"))).is_err());
        assert!(read(&archive(&LIST.replace("04CA9DA5", "mask"))).is_err());
        let whole = archive(LIST);
        assert!(read(&whole[..whole.len() - 40]).is_err());
    }
}
