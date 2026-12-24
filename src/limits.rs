//! The window about room for packs: why a pack wasn't loaded, how much room there shall be, and merging packs
//! into one. It opens in the middle of the screen, apart from the menu: by itself when a pack found no room,
//! and with the mod's own key, and when another mod asks for it.
//!
//! It is VIper's menu as far as keys and pad go, but shown by the movie of `window.rs`.

use alloc::format;
use alloc::string::{String, ToString};
use alloc::vec::Vec;

use viper::menu::{Event, Menu, Page, Row};
use viper::{Flow, Game};
use viper_rt::sys;

use crate::{lang, merge, pack, window};

pub const PAGE: u32 = 0x4C49_4D54;
/// Read by viper_pack_slots.dll when the game starts (pack_slots).
const FILE: &str = "pack_slots.txt";
/// Room for packs that can be chosen.
const ROOM: core::ops::RangeInclusive<u32> = 3..=32;
const ROOM_ROW: usize = 0;
const MERGE_ROW: usize = 1;
const ROWS: usize = 3;

#[derive(Default)]
pub struct Limits {
    room: u32,
    /// What was last drawn.
    shown: Option<(String, usize, String)>,
    /// The packs that will be merged at the next start.
    asked: Option<Vec<String>>,
    problem: bool,
}

/// `packs = 8` in the file, as viper_pack_slots.dll reads it.
fn chosen(text: &str) -> Option<u32> {
    let line = text.lines().map(str::trim).find(|l| l.starts_with("packs"))?;
    line.split_once('=')?.1.trim().parse::<u32>().ok().map(|n| n.clamp(*ROOM.start(), *ROOM.end()))
}

/// Has the window open. A moment later, as another menu may be closing.
pub fn open_soon(g: &Game<'_>) {
    g.after(150, |g| {
        g.open_menu();
        Ok(())
    });
}

/// When the packs have been dealt with and the player is in the world: tells of what went wrong with them.
pub fn watch(g: &Game<'_>) {
    let mut there = 0;
    g.every(1000, move |g| {
        if !pack::ready() || g.player().is_err() {
            return Ok(Flow::Continue);
        }
        // Not in the first moments, when the picture is still coming.
        there += 1;
        if there < 6 {
            return Ok(Flow::Continue);
        }
        match pack::merged() {
            Some(Ok(done)) => {
                let _ = g.help_text(&lang::tr(&format!(/*tr*/ "Packs merged: {done}")), 10_000);
            }
            Some(Err(_)) => open_soon(g),
            None if pack::without_room().next().is_some() => open_soon(g),
            None => {}
        }
        Ok(Flow::Stop)
    });
}

impl Limits {
    pub fn open(&mut self, g: &Game<'_>) -> Page {
        self.shown = None;
        self.problem = false;
        self.asked = merge::asked();
        self.room = g.read_mod_text(FILE).ok().and_then(|t| chosen(&t)).or(pack::helper()).unwrap_or(*ROOM.start());
        let rows = (0..ROWS).map(|_| Row::action("")).collect();
        Page::new(PAGE, "Room for packs", rows).drawn_by_mod()
    }

    pub fn event(&mut self, g: &Game<'_>, menu: &mut Menu, event: &Event) {
        match *event {
            Event::Side { right, .. } if menu.page().is_some_and(|p| p.selected() == ROOM_ROW) => self.step(g, right),
            Event::Selected { row: ROOM_ROW, .. } => self.step(g, true),
            Event::Selected { row: MERGE_ROW, .. } => {
                self.problem = !match &self.asked {
                    Some(_) => merge::take_back(),
                    None => {
                        let packs = pack::to_merge();
                        packs.len() < 2 || merge::ask(&packs)
                    }
                };
                self.asked = merge::asked();
            }
            Event::Selected { .. } => menu.close(),
            _ => {}
        }
    }

    fn step(&mut self, g: &Game<'_>, right: bool) {
        if pack::helper().is_none() {
            return;
        }
        let to = if right { self.room + 1 } else { self.room - 1 };
        // Enter goes round, for a pad's one button too.
        self.room = if ROOM.contains(&to) { to } else if right { *ROOM.start() } else { *ROOM.end() };
        let text = format!("# Room for packs with cloth or fur, read when the game starts.\npacks = {}\n", self.room);
        self.problem = g.write_mod_file(FILE, text.as_bytes()).is_err();
    }

    /// Draws the window if anything in it is new.
    pub fn tick(&mut self, g: &Game<'_>, menu: &Menu, window: &window::Shared) {
        let Some(at) = menu.page().map(Page::selected) else { return };
        let packs = pack::to_merge();
        let room = pack::helper().map_or(/*tr*/ "fixed".to_string(), |_| format!("< {} >", self.room));
        let merging = match &self.asked {
            Some(_) => /*tr*/ "at next start".to_string(),
            None if packs.len() < 2 => /*tr*/ "nothing to merge".to_string(),
            None => format!(/*tr*/ "{} packs", packs.len()),
        };
        let rows = [(/*tr*/ "Room for packs", room), (/*tr*/ "Merge into one pack", merging), (/*tr*/ "Close", String::new())];
        let rows = rows.iter().map(|(l, d)| window::row(l, d)).collect::<Vec<_>>().join("\n");
        let view = (rows, at, self.text());
        if self.shown.as_ref() != Some(&view) && window.rows(g, "Room for packs", &view.0, view.1 as i32, &view.2) {
            self.shown = Some(view);
        }
    }

    fn text(&self) -> String {
        let left_out: Vec<&str> = pack::without_room().collect();
        if pack::list().is_empty() {
            return lang::tr(/*tr*/ "Put a pack (its .rpf and .ttpf) in mods/viper_custom_packs_loader/packs and start the game again.");
        }
        let mut out = Vec::new();
        let loaded: Vec<&str> = pack::list().iter().filter(|p| p.loaded()).map(|p| p.name.as_str()).collect();
        if !loaded.is_empty() {
            out.push(format!(/*tr*/ "LOADED: {}", names(&loaded)));
        }
        if let Some(Err(why)) = pack::merged() {
            out.push(format!(/*tr*/ "Merging didn't work: {why}."));
        }
        if !left_out.is_empty() {
            out.push(format!(/*tr*/ "NOT LOADED: {}", names(&left_out)));
        }
        if pack::too_many() {
            out.push(/*tr*/ "WHY\nEach pack brings one file of textures, and the game stops when there are more than 255 of them, its own counted in. Merged packs share one file.".to_string());
        } else if let Some((all, room)) = pack::room() {
            out.push(format!(
                /*tr*/ "WHY\nThe game keeps one place for each pack with cloth or fur, however many items are in it. It made {all} at its start: 5 are its own and 1 stays free, so {room} of your packs fit. One more would stop the game."
            ));
        }
        out.push(/*tr*/ "WHAT HELPS\nMake more room, or merge the packs into one, which takes one place. What you wear and your saves stay as they are.".to_string());
        match pack::helper() {
            None => out.push(/*tr*/ "More room needs viper_pack_slots.dll in the mods folder beside vodka.exe. It isn't there. Merging works without it.".to_string()),
            Some(now) if now != self.room => out.push(format!(/*tr*/ "Saved: room for {} packs. Start the game again.", self.room)),
            _ => {}
        }
        if let Some(packs) = &self.asked {
            out.push(format!(/*tr*/ "When the game starts again, these become one pack: {}. The old files are kept in packs/merged_from.", names(packs)));
        }
        if self.problem {
            out.push(/*tr*/ "The mod's folder can't be written to.".to_string());
        }
        // Each by itself: a text of several lines is one text for the translation.
        out.iter().map(|t| lang::tr(t)).collect::<Vec<_>>().join("\n\n")
    }
}

/// As many names as the window has room for.
fn names<T: AsRef<str>>(all: &[T]) -> String {
    const SHOWN: usize = 6;
    let some = all.iter().take(SHOWN).map(AsRef::as_ref).collect::<Vec<_>>().join(", ");
    if all.len() > SHOWN { format!("{some} (+{})", all.len() - SHOWN) } else { some }
}

/// For the log.
pub fn setting() -> Option<u32> {
    let path = sys::WidePath::join(&[&sys::exe_dir()], &format!("mods\\viper_custom_packs_loader\\{FILE}"));
    chosen(core::str::from_utf8(&sys::read_file(&path, 4096)?).ok()?)
}

#[cfg(test)]
mod tests {
    use super::{chosen, names};

    #[test]
    fn long_lists_are_cut() {
        assert_eq!(names(&["a", "b"]), "a, b");
        assert_eq!(names(&["a"; 30]), "a, a, a, a, a, a (+24)");
    }

    #[test]
    fn reads_the_setting() {
        assert_eq!(chosen("# how many\r\npacks = 8\r\n"), Some(8));
        assert_eq!((chosen("packs=0"), chosen("packs = 900")), (Some(3), Some(32)));
        assert_eq!((chosen(""), chosen("packs = many")), (None, None));
    }
}
