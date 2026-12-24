//! viper_pack_slots.dll, for the `mods` folder beside vodka.exe.
//!
//! The game has a store for the maps of cloths, one for each pack with cloth or fur. Its size is read once, at the
//! very start, long before mods of the menu's sort are loaded, and one map too many stops the game. VODKA loads this
//! file before it loads the game. When the game is there, and before any of it runs, the size the player chose in the
//! Custom packs loader is put in place of the look-up: `call look_up` becomes `mov eax, size`, five bytes for five.
//!
//! The choice is in `mods\viper_custom_packs_loader\pack_slots.txt` in the game's folder: `packs = 8`.
//! Another build of the game, where those bytes aren't found, is left as it is.
//!
//! Build it from another folder than the mod's, whose linker settings are not for this one: see README.md here.
#![cfg(windows)]

use std::ffi::c_void;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU32, Ordering};

/// Of the game build this is for: its time stamp, the place, and what is there.
const STAMP: u32 = 0x6AF7_83D4;
const PLACE: usize = 0x05A7_9937;
const CALL: [u8; 5] = [0xE8, 0x04, 0x56, 0x65, 0xFF];
/// The game's own maps, and one place that stays free. Without a choice the size is the game's own: 9.
const OTHERS: u32 = 6;
const USUAL: u32 = 3;
const MOST: u32 = 32;
const SETTING: &str = "mods/viper_custom_packs_loader/pack_slots.txt";

static SIZE: AtomicU32 = AtomicU32::new(OTHERS + USUAL);

#[repr(C)]
struct Text {
    bytes: u16,
    room: u16,
    at: *const u16,
}

#[repr(C)]
struct Loaded {
    flags: u32,
    full: *const Text,
    base_name: *const Text,
    base: *mut u8,
    size: u32,
}

#[link(name = "ntdll", kind = "raw-dylib")]
extern "system" {
    fn LdrRegisterDllNotification(flags: u32, f: extern "system" fn(u32, *const Loaded, *mut c_void), context: *mut c_void, cookie: *mut *mut c_void) -> i32;
}
#[link(name = "kernel32")]
extern "system" {
    fn VirtualProtect(at: *mut c_void, size: usize, new: u32, old: *mut u32) -> i32;
    fn GetCurrentProcess() -> *mut c_void;
    fn FlushInstructionCache(process: *mut c_void, at: *const c_void, size: usize) -> i32;
}

/// The number in `packs = 8`; a line that starts with # is a remark.
fn chosen(text: &str) -> Option<u32> {
    let line = text.lines().map(str::trim).find(|l| l.starts_with("packs"))?;
    line.split_once('=')?.1.trim().parse::<u32>().ok().map(|n| n.clamp(USUAL, MOST))
}

/// The setting lies in the folder of the game, whose .exe VODKA is started with.
fn setting() -> Option<u32> {
    let folders = std::env::args_os().skip(1).map(PathBuf::from).filter(|p| p.extension().is_some_and(|e| e.eq_ignore_ascii_case("exe")));
    folders.filter_map(|exe| std::fs::read_to_string(exe.parent()?.join(SETTING)).ok()).find_map(|t| chosen(&t))
}

/// Runs for every library, on the thread that loads it, before any of its code does.
extern "system" fn on_library(reason: u32, what: *const Loaded, _: *mut c_void) {
    const IS_LOADED: u32 = 1;
    if reason != IS_LOADED {
        return;
    }
    // SAFETY: Windows gives a valid record; the image is mapped for its whole size, and every read is inside it.
    unsafe {
        let what = &*what;
        let name = &*what.base_name;
        let name = String::from_utf16_lossy(std::slice::from_raw_parts(name.at, name.bytes as usize / 2));
        if !name.to_ascii_lowercase().starts_with("larp-image-") || (what.size as usize) < PLACE + CALL.len() {
            return;
        }
        let header = what.base.add(0x3C).cast::<u32>().read_unaligned() as usize;
        let stamp = what.base.add(header + 8).cast::<u32>().read_unaligned();
        let at = what.base.add(PLACE);
        if stamp != STAMP || at.cast::<[u8; 5]>().read() != CALL {
            eprintln!("viper_pack_slots: another build of the game, nothing changed");
            return;
        }
        let size = SIZE.load(Ordering::Relaxed);
        let mut new = [0xB8, 0, 0, 0, 0];
        new[1..].copy_from_slice(&size.to_le_bytes());
        let mut old = 0;
        const WRITE: u32 = 0x40;
        if VirtualProtect(at.cast(), new.len(), WRITE, &mut old) == 0 {
            eprintln!("viper_pack_slots: the game's code can't be written to, nothing changed");
            return;
        }
        at.cast::<[u8; 5]>().write(new);
        VirtualProtect(at.cast(), new.len(), old, &mut old);
        FlushInstructionCache(GetCurrentProcess(), at.cast(), new.len());
        eprintln!("viper_pack_slots: room for {} packs with cloth or fur ({size} maps)", size - OTHERS);
    }
}

/// # Safety
/// Called by Windows.
#[no_mangle]
pub unsafe extern "system" fn DllMain(_: *mut c_void, reason: u32, _: *mut c_void) -> i32 {
    if reason == 1 {
        SIZE.store(OTHERS + setting().unwrap_or(USUAL), Ordering::Relaxed);
        let mut cookie = std::ptr::null_mut();
        LdrRegisterDllNotification(0, on_library, std::ptr::null_mut(), &mut cookie);
    }
    1
}

#[cfg(test)]
mod tests {
    use super::chosen;

    #[test]
    fn reads_the_setting() {
        assert_eq!(chosen("# how many\r\npacks = 8\r\n"), Some(8));
        assert_eq!((chosen("packs=0"), chosen("packs = 900")), (Some(3), Some(32)));
        assert_eq!((chosen(""), chosen("packs = many"), chosen("# packs = 5")), (None, None, None));
    }
}
