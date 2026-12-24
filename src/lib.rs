//! Custom packs loader: has the game load packs of own clothes, hair and body parts (made with the Blender add-on
//! in `blender/`) as it loads its own, and tells other mods what is in them. It dresses nobody: that is for the
//! mods that ask it, see `api.rs` and docs/API.md.

#![cfg_attr(not(test), no_std)]
#![cfg_attr(test, allow(dead_code))]

extern crate alloc;

mod api;
mod archive;
mod flat;
mod guard;
mod lang;
mod limits;
mod merge;
mod pack;
mod pools;
mod safe_mem;
mod stores;
mod window;

use viper::menu::{Event, Menu, MenuHandler, Page};
use viper::{Flow, Game, Mod, Result};

#[cfg(not(test))]
viper::register!(register);

fn register(m: &mut Mod) {
    m.author("Viper Mods").description("Loads packs of own clothes, hair and body parts for other mods to use");
    safe_mem::install();
    lang::start(m.setting("language"));
    // Before any save is read, as it may hold an item of a pack; then the packs, right after the game's own.
    guard::start();
    if m.setting_bool("load_packs").unwrap_or(true) {
        pack::start();
    } else {
        viper::log!("pack: turned off in the settings (load_packs)");
    }
    api::register(m);
    m.on_start(|g| {
        lang::follow();
        g.every(1000, |_| {
            lang::follow();
            Ok(Flow::Continue)
        });
        if pack::list().is_empty() {
            let _ = g.write_mod_file("packs/put packs here.txt", b"A pack is two files with one name, .rpf and .ttpf. The game loads them at its next start.\r\n");
        }
        limits::watch(g);
        pack::watch(g);
        Ok(())
    });
    m.on_unload(|_| {
        safe_mem::uninstall();
        Ok(())
    });
    m.mod_menu(Room::default());
}

/// The mod's menu is the one window about room for packs.
#[derive(Default)]
struct Room {
    limits: limits::Limits,
    window: window::Shared,
}

impl MenuHandler for Room {
    fn open(&mut self, g: &Game<'_>) -> Result<Page> {
        Ok(self.limits.open(g))
    }

    fn event(&mut self, g: &Game<'_>, menu: &mut Menu, event: Event) -> Result<()> {
        self.limits.event(g, menu, &event);
        Ok(())
    }

    fn tick(&mut self, g: &Game<'_>, menu: &mut Menu) {
        self.limits.tick(g, menu, &self.window);
    }

    fn closed(&mut self, g: &Game<'_>) {
        self.window.hide(g);
    }
}
