//! What other mods can ask (docs/API.md). An answer holds at most 4 KB, so lists come in parts: each answer says
//! where the next one starts.

use alloc::format;
use alloc::string::String;

use viper::{Args, Mod};

use crate::{limits, pack, stores};

/// Goes up when an answer's form changes in a way older mods can't read.
pub const VERSION: i64 = 1;
/// Letters of a list in one answer.
const PART: usize = 3000;

pub fn register(m: &mut Mod) {
    m.export("packs", "from -> version, count, next, lines: name, items, state", |_, args| {
        let line = |p: &pack::Pack| format!("{}\t{}\t{}", p.name, p.items.len(), p.state());
        Ok(answer(pack::list().iter().map(line), from(args)))
    });
    m.export("items", "from -> version, count, next, lines: hash, ready, pack, base name, label, credit", |_, args| {
        if from(args) == 0 {
            stores::read_waiting();
        }
        let items = pack::list().iter().flat_map(|p| p.items.iter().map(move |i| (p, i)));
        let line = |(p, i): (&pack::Pack, &crate::archive::Item)| {
            let ready = p.loaded() && pack::missing_of(i).is_empty();
            format!("{:08X}\t{}\t{}\t{}\t{}\t{}", i.hash, u8::from(ready), p.name, i.base, i.label, i.credit)
        };
        Ok(answer(items.map(line), from(args)))
    });
    m.export("room", "-> version, packs with cloth or fur that fit, packs left out", |_, _| {
        let left_out = pack::without_room().count() as i64;
        Ok(Args::new().with(VERSION).with(pack::room().map_or(-1, |r| i64::from(r.1))).with(left_out))
    });
    m.export("open", "shows the window about room for packs", |g, _| {
        limits::open_soon(g);
        Ok(Args::new().with(VERSION))
    });
}

fn from(args: &Args) -> usize {
    args.int(0).and_then(|n| usize::try_from(n).ok()).unwrap_or(0)
}

/// The version, how many lines there are, the first one that isn't in this answer, and the lines.
fn answer(lines: impl Iterator<Item = String>, from: usize) -> Args {
    let (mut text, mut next, mut count) = (String::new(), from, 0);
    for (n, line) in lines.enumerate() {
        count = n + 1;
        // One line always goes in, cut if need be: a list that stands still would be asked for without end.
        if n != next || !text.is_empty() && text.len() + line.len() >= PART {
            continue;
        }
        if !text.is_empty() {
            text.push('\n');
        }
        text.extend(line.chars().take(PART / 4));
        next += 1;
    }
    Args::new().with(VERSION).with(count as i64).with(next as i64).with(text.as_str())
}

#[cfg(test)]
mod tests {
    extern crate std;
    use super::*;
    use alloc::vec::Vec;

    #[test]
    fn a_long_list_comes_in_parts() {
        let all: Vec<String> = (0..500).map(|i| format!("{i:08X}\t1\tsome_pack\tan_item_{i}\t\u{448}\u{430}\u{43F}\u{43A}\u{430}\t")).collect();
        let (mut got, mut at, mut parts) = (Vec::new(), 0, 0);
        while at < all.len() {
            let a = answer(all.iter().cloned(), at);
            assert_eq!((a.int(0), a.int(1)), (Some(VERSION), Some(500)));
            assert!(a.encode().len() < 4096);
            got.extend(a.str(3).unwrap().split('\n').map(String::from));
            let next = a.int(2).unwrap() as usize;
            assert!(next > at);
            (at, parts) = (next, parts + 1);
        }
        assert_eq!(got, all);
        assert!(parts > 3);
        let end = answer(all.iter().cloned(), 500);
        assert_eq!((end.int(2), end.str(3)), (Some(500), Some("")));
        // Nothing at all, and a line longer than an answer.
        assert_eq!(answer(core::iter::empty(), 0).int(1), Some(0));
        let long = answer([String::from_iter(core::iter::repeat_n('\u{4E00}', 9000))].into_iter(), 0);
        assert!(long.encode().len() < 4096 && long.int(2) == Some(1));
    }
}
