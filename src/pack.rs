//! Loads our content packs (every `packs/<pack>.rpf`, textures in `<pack>.ttpf` beside it) with
//! the game's own functions, right after the game has loaded its last pack and before it reads a save.
//!
//! Three small hooks, all on code that runs only while archives are opened:
//! - the game's pack loader (0x1D4C980): when it has finished `story000`, ours are loaded on the same
//!   thread, with the same steps;
//! - the signature check (0xDAED40): passes for our archives only, as we can't sign them;
//! - "read an archive's table again" (0xFA87E0): the game drops the table of an archive once it is
//!   indexed and reads it back when something in it is needed, which checks the signature once more.
//!
//! When a session ends (another save is loaded), the game takes every pack out of its list again, ours too,
//! and frees the texture pools. It brings back only its own, so ours are loaded again after `story000`.

use alloc::string::String;
use alloc::vec::Vec;
use core::ffi::c_void;
use core::sync::atomic::{AtomicBool, AtomicPtr, AtomicU32, AtomicUsize, Ordering};
use Ordering::{AcqRel, Acquire, Relaxed, Release};

use viper::{Flow, Game};
use viper_rt::hooks;
use viper_rt::link::game_addr;
use viper_rt::sys;

use crate::archive::{self, Item};
use crate::safe_mem::try_read as get;
use crate::{guard, pools, stores};

const VERIFY: u32 = 0x00DA_ED40;
const VERIFY_BYTES: [u8; 17] = [0x48, 0x83, 0xec, 0x48, 0x44, 0x8a, 0x02, 0x44, 0x0f, 0xb7, 0x4a, 0x02, 0x48, 0x8d, 0x44, 0x24, 0x28];
const REREAD: u32 = 0x00FA_87E0;
const REREAD_BYTES: [u8; 14] = [0x56, 0x57, 0x48, 0x83, 0xec, 0x28, 0x4c, 0x8b, 0x41, 0x18, 0x48, 0x8d, 0x79, 0x28];
const LOADER: u32 = 0x01D4_C980;
const LOADER_BYTES: [u8; 19] = [0x41, 0x57, 0x41, 0x56, 0x41, 0x55, 0x41, 0x54, 0x56, 0x57, 0x55, 0x53, 0x48, 0x81, 0xec, 0x98, 0x00, 0x00, 0x00];

/// `(out, path, 0)`: opens an archive.
const OPEN: u32 = 0x00FC_21C0;
/// The game's list of archives; the archive of number `n` is at `[+0x20][n - 0x3E8]`.
const ARCHIVES: u32 = 0x098D_4B30;
const FIRST: usize = 0x3E8;
/// The game's pack manager (a pointer): `+0xC` packs, `+0x10` the list, `PACK` bytes each.
const MANAGER: u32 = 0x099A_A6C0;
const PACK: usize = 0x200;
const ROOT: usize = 0x8;
const HASH: usize = 0x140;
const STATE: usize = 0x1e0;
const EXECUTED: usize = 0x1f0;
const MOUNTED: u32 = 2;
/// `(device)`: takes a device out of all the names it is mounted under; none is fine too.
const UNMOUNT: u32 = 0x028C_B640;
/// `(manager, path, 0 = a mounted folder, 0, 0, 0)`; `(pack)`; `(pack)`; `(manager, name hash)`.
const ADD: u32 = 0x0275_9E60;
const READ_SETUP: u32 = 0x0275_7EC0;
const MOUNT: u32 = 0x0275_8180;
const EXECUTE_ALL: u32 = 0x0275_AEF0;

/// The game's store of cloth maps (one for each pack with cloth): `+0x10` places, `+0x48` taken. With all
/// of them taken the game stops itself on the next one.
const CLOTH_MAPS: u32 = 0x0925_10C8;

/// Where the game looks that size up; viper_pack_slots.dll puts `mov eax, places` there before the game runs.
const CLOTH_PLACES: u32 = 0x05A7_9937;
/// Places that aren't for our packs: the game's own five, and one that stays free.
const NOT_OURS: u32 = 6;

const DIR: &str = "G:/mods/viper_custom_packs_loader/packs";
/// The same folder under the name our packs give for their textures: the game opens those only as
/// files on disk.
const POOL_DEVICE: &str = "viper_pool:/";
/// The game's last pack: with it in, everything ours adds to is there.
const LAST_OF_GAME: &str = "story000:/";

static VERIFY_REAL: AtomicUsize = AtomicUsize::new(0);
static REREAD_REAL: AtomicUsize = AtomicUsize::new(0);
static LOADER_REAL: AtomicUsize = AtomicUsize::new(0);
static WANTED: AtomicBool = AtomicBool::new(false);
/// Above 0 while one of our archives is being opened or read again.
static PASS: AtomicU32 = AtomicU32::new(0);
/// Our archives (the game's objects): up to three for each pack, itself and those in it with the models and the cloth.
static OURS: [AtomicUsize; 3 * MOST] = [const { AtomicUsize::new(0) }; 3 * MOST];
static REREADS: AtomicU32 = AtomicU32::new(0);

const IN_THE_GAME: &str = "in the game";

/// The most packs that are looked at. The game's own limit is that of its texture pools, see `pools::room`.
const MOST: usize = 240;

/// Why a pack found no room.
const CLOTH: u32 = 1;
const POOLS: u32 = 2;

const NOT_YET: u32 = 0;
const BUSY: u32 = 1;
/// Mounted, but the game wasn't taking in files at that moment.
const WAITS: u32 = 2;
const LOADED: u32 = 3;
const FAILED: u32 = 4;

/// One of our packs.
pub struct Pack {
    pub name: String,
    pub items: Vec<Item>,
    /// It has a map of simulated cloth: see `load`.
    cloth: bool,
    /// `<name>:/`, zero-terminated; the game may keep the pointer.
    device: String,
    status: AtomicU32,
    /// The number of its model archive.
    models: AtomicU32,
    /// The game's objects for the opened archive and its table; kept, and mounted again in the next session.
    archive: AtomicUsize,
    table: AtomicUsize,
    /// It was in the game before, in an earlier session.
    again: AtomicBool,
    /// Left out because the game has no place for one more: `CLOTH`, `POOLS`, or 0.
    no_room: AtomicU32,
}

impl Pack {
    fn prefix(&self) -> &str {
        &self.device[..self.device.len() - 1]
    }

    /// In the game, and its models can be streamed.
    pub fn loaded(&self) -> bool {
        self.status.load(Acquire) == LOADED
    }

    fn waits(&self) -> bool {
        matches!(self.status.load(Acquire), NOT_YET | BUSY | WAITS)
    }

    pub fn state(&self) -> &'static str {
        match self.status.load(Acquire) {
            LOADED => "loaded",
            FAILED if self.no_room.load(Acquire) != 0 => "no room",
            FAILED => "failed",
            _ => "not loaded yet",
        }
    }
}

/// The packs found when the mod was loaded; never changed or freed after that.
static PACKS: AtomicPtr<Vec<Pack>> = AtomicPtr::new(core::ptr::null_mut());

pub fn list() -> &'static [Pack] {
    // SAFETY: null, or the list `start` made and leaked.
    unsafe { PACKS.load(Acquire).as_ref() }.map_or(&[], |v| v.as_slice())
}

/// Every item of every pack.
pub fn items() -> impl Iterator<Item = &'static Item> {
    list().iter().flat_map(|p| p.items.iter())
}

pub fn item(hash: u32) -> Option<&'static Item> {
    items().find(|i| i.hash == hash)
}

/// The game's 16-byte string at `at`: inline when the top bit of its last byte is set, else a pointer.
fn text(at: usize) -> String {
    let Some(raw) = get::<[u8; 16]>(at) else { return String::new() };
    let mut out = String::new();
    let from = if raw[15] & 0x80 != 0 { at } else { usize::from_le_bytes(raw[..8].try_into().unwrap_or([0; 8])) };
    let most = if raw[15] & 0x80 != 0 { 15 } else { 120 };
    for i in 0..most {
        match get::<u8>(from + i) {
            Some(c) if c != 0 => out.push(c as char),
            _ => break,
        }
    }
    out
}

fn manager() -> Option<usize> {
    get::<usize>(game_addr(MANAGER)).filter(|&m| m > 0x1_0000)
}

fn packs(manager: usize) -> Option<(usize, usize)> {
    Some((get::<usize>(manager + 0x10)?, get::<u32>(manager + 0xc)? as usize))
}

/// The pack mounted as `root`.
fn pack_at(manager: usize, root: &str) -> Option<usize> {
    let (list, n) = packs(manager)?;
    (0..n.min(256)).map(|i| list + i * PACK).find(|&p| text(p + ROOT) == root)
}

/// Whether the game has mounted its last pack and taken in its files.
fn game_packs_in() -> bool {
    manager()
        .and_then(|m| pack_at(m, LAST_OF_GAME))
        .is_some_and(|p| get::<u32>(p + STATE) == Some(MOUNTED) && get::<u16>(p + EXECUTED).unwrap_or(0) > 0)
}

/// Every open archive of our packs: `(number, object, path)`.
fn archives(mut f: impl FnMut(u32, usize, &str)) {
    let Some(all) = get::<usize>(game_addr(ARCHIVES)).and_then(|a| get::<usize>(a + 0x20)) else { return };
    for i in 0..8000usize {
        let Some(object) = get::<usize>(all + i * 8) else { return };
        if object == 0 {
            continue;
        }
        let Some(path) = get::<usize>(object + 0x38).filter(|&p| p != 0) else { continue };
        let Some(start) = get::<[u8; 16]>(path) else { continue };
        if list().iter().any(|p| start.starts_with(p.prefix().as_bytes())) {
            let mut name = String::new();
            for k in 0..96 {
                match get::<u8>(path + k) {
                    Some(c) if c != 0 => name.push(c as char),
                    _ => break,
                }
            }
            f((FIRST + i) as u32, object, &name);
        }
    }
}

fn remember(archive: usize) {
    if OURS.iter().any(|o| o.load(Relaxed) == archive) {
        return;
    }
    for o in &OURS {
        if o.compare_exchange(0, archive, AcqRel, Acquire).is_ok() {
            return;
        }
    }
}

/// Runs `f` with the signature check passing.
fn unsigned<R>(f: impl FnOnce() -> R) -> R {
    PASS.fetch_add(1, AcqRel);
    let r = f();
    PASS.fetch_sub(1, AcqRel);
    r
}

extern "system" fn on_verify(table: usize, part: usize) -> bool {
    if PASS.load(Acquire) != 0 {
        return true;
    }
    // SAFETY: the game's function, through its trampoline.
    let real: extern "system" fn(usize, usize) -> bool = unsafe { core::mem::transmute(VERIFY_REAL.load(Relaxed)) };
    real(table, part)
}

/// `reader + 8` is the archive whose table is read again.
extern "system" fn on_reread(reader: usize) -> usize {
    // SAFETY: the game's function, through its trampoline; it reads the same field first thing.
    let (real, archive) = unsafe {
        let real: extern "system" fn(usize) -> usize = core::mem::transmute(REREAD_REAL.load(Relaxed));
        (real, *((reader + 8) as *const usize))
    };
    if archive == 0 || !OURS.iter().any(|o| o.load(Relaxed) == archive) {
        return real(reader);
    }
    if REREADS.fetch_add(1, Relaxed) < 5 {
        viper::log!("pack: the game reads the table of our archive {archive:X} again");
    }
    unsigned(|| real(reader))
}

extern "system" fn on_loader(a: usize, b: usize, c: usize, d: usize) -> usize {
    // SAFETY: the game's function, through its trampoline.
    let real: extern "system" fn(usize, usize, usize, usize) -> usize = unsafe { core::mem::transmute(LOADER_REAL.load(Relaxed)) };
    let r = real(a, b, c, d);
    after_a_new_session();
    if list().iter().any(|p| p.status.load(Acquire) == NOT_YET) && game_packs_in() {
        load("after the game's packs");
        packs_are_in();
    }
    r
}

/// If the game's packs are in again but ours aren't in the list any more, another session has begun: has
/// ours loaded again.
fn after_a_new_session() {
    if !list().iter().any(Pack::loaded) || !game_packs_in() {
        return;
    }
    let Some(manager) = manager() else { return };
    let mut gone = 0;
    for p in list().iter().filter(|p| p.loaded() && pack_at(manager, p.prefix()).is_none()) {
        p.again.store(true, Release);
        p.status.store(NOT_YET, Release);
        gone += 1;
    }
    if gone == 0 {
        return;
    }
    viper::log!("pack: a new session: the game took {gone} pack(s) of ours out; they are loaded again");
    // The archives inside ours are opened anew; those that stay are remembered again as they are mounted.
    if !list().iter().any(Pack::loaded) {
        for o in &OURS {
            o.store(0, Release);
        }
    }
    guard::not_made_yet();
}

/// The packs in the folder, in the order of their names.
fn find() -> Vec<Pack> {
    let dir = sys::WidePath::join(&[&sys::exe_dir()], archive::DIR);
    let mut names: Vec<String> = sys::list_dir(&dir)
        .unwrap_or_default()
        .iter()
        .map(|e| e.name.to_lowercase())
        .filter(|n| n.ends_with(".rpf"))
        .collect();
    names.sort();
    let mut out: Vec<Pack> = Vec::new();
    for file in names {
        let path = |f: &str| sys::WidePath::join(&[&sys::exe_dir()], &alloc::format!("{}\\{f}", archive::DIR));
        let read = sys::read_file(&path(&file), archive::HEAD).ok_or("can't be read").and_then(|b| archive::read(&b));
        let archive::Listed { name, cloth, items } = match read {
            Ok(x) => x,
            Err(why) => {
                viper::log!("pack: {file} is left out: {why}");
                continue;
            }
        };
        let same = |i: &Item| out.iter().find(|p| p.items.iter().any(|o| o.hash == i.hash)).map(|p| p.name.as_str());
        let why = if file != alloc::format!("{name}.rpf") {
            Some(alloc::format!("it was renamed, its name is {name}.rpf"))
        } else if sys::file_attributes(&path(&alloc::format!("{name}.ttpf"))).is_none() {
            Some(alloc::format!("{name}.ttpf isn't beside it"))
        } else if let Some((i, p)) = items.iter().find_map(|i| same(i).map(|p| (i, p))) {
            Some(alloc::format!("{} ({:08X}) is in {p}.rpf too", i.label, i.hash))
        } else if out.len() == MOST {
            Some(alloc::format!("{MOST} packs is the most"))
        } else {
            None
        };
        if let Some(why) = why {
            viper::log!("pack: {file} is left out: {why}");
            continue;
        }
        viper::log!("pack: {file}: {} item(s)", items.len());
        out.push(Pack { device: alloc::format!("{name}:/\0"), name, cloth, items, status: AtomicU32::new(NOT_YET), models: AtomicU32::new(0),
            archive: AtomicUsize::new(0),
            table: AtomicUsize::new(0),
            again: AtomicBool::new(false),
            no_room: AtomicU32::new(0),
        });
    }
    out
}

/// What came of a merge the player had asked for.
static MERGED: AtomicPtr<Result<String, String>> = AtomicPtr::new(core::ptr::null_mut());

pub fn merged() -> Option<&'static Result<String, String>> {
    // SAFETY: null, or what `start` made and leaked.
    unsafe { MERGED.load(Acquire).as_ref() }
}

/// The packs that found no room.
pub fn without_room() -> impl Iterator<Item = &'static str> {
    list().iter().filter(|p| p.no_room.load(Acquire) != 0 && !p.loaded()).map(|p| p.name.as_str())
}

/// Whether there are too many packs altogether, with cloth or without.
pub fn too_many() -> bool {
    list().iter().any(|p| p.no_room.load(Acquire) == POOLS && !p.loaded())
}

/// Places the game made, and how many packs of ours with cloth or fur fit in.
pub fn room() -> Option<(u32, u32)> {
    cloth_maps().map(|(_, places)| (places, places.saturating_sub(NOT_OURS)))
}

/// The room viper_pack_slots.dll made for our packs; `None` if it isn't there.
pub fn helper() -> Option<u32> {
    let code = get::<[u8; 5]>(game_addr(CLOTH_PLACES))?;
    (code[0] == 0xB8).then(|| u32::from_le_bytes([code[1], code[2], code[3], code[4]]).saturating_sub(NOT_OURS))
}

/// The packs that merging is for: those that need a place each; all of them if there are too many altogether.
pub fn to_merge() -> Vec<&'static str> {
    let all = too_many();
    list().iter().filter(|p| all || p.cloth).map(|p| p.name.as_str()).collect()
}

/// The packs have just been loaded (on the game's loading thread).
fn packs_are_in() {
    if items().flat_map(|i| &i.textures).any(|&k| pools::has(k)) {
        pools::rebuild_index();
    }
    viper::log!("pack: right after loading, missing: [{}]", missing_of_packs());
}

/// Which parts of an item the game hasn't taken in from its pack yet.
pub fn missing_of(i: &Item) -> Vec<&'static str> {
    let mut out = Vec::new();
    if stores::object_of(i.model).is_none() {
        out.push("the model");
    }
    if !stores::in_registry(i.model) {
        out.push("the model's registry row");
    }
    if !i.textures.iter().all(|&k| pools::has(k)) {
        out.push("the textures");
    }
    if !stores::has_piece(i.hash) {
        out.push("the catalogue item");
    }
    out
}

/// The same for every item of the packs that were loaded, as text.
fn missing_of_packs() -> String {
    let parts: Vec<String> = list()
        .iter()
        .filter(|p| p.loaded())
        .flat_map(|p| &p.items)
        .map(|i| (i, missing_of(i)))
        .filter(|(_, m)| !m.is_empty())
        .map(|(i, m)| alloc::format!("{}: {}", i.label, m.join(", ")))
        .collect();
    parts.join("; ")
}

/// Sees, once the game runs, that everything in the packs has been taken in, and helps where the game no
/// longer does it by itself.
pub fn watch(g: &Game<'_>) {
    if !wanted() {
        return;
    }
    // So a save that holds an item can be loaded after its pack is taken away.
    let _ = g.write_mod_file(guard::FILE, guard::text().as_bytes());
    let mut tries = 0u32;
    g.every(500, move |_g| {
        tries += 1;
        if !wanted() || tries > 120 {
            viper::log!("pack: given up; missing: {}", missing_of_packs());
            return Ok(Flow::Stop);
        }
        if !ready() {
            return Ok(Flow::Continue);
        }
        let mut missing = missing_of_packs();
        if tries == 1 {
            viper::log!("pack: in the game, before any help, missing: [{missing}]; {}", table_state());
        }
        if !missing.is_empty() {
            stores::read_waiting();
            missing = missing_of_packs();
        }
        if !missing.is_empty() {
            return Ok(Flow::Continue);
        }
        // Names of the packs' textures resolve from now on.
        pools::rebuild_index();
        for i in items().take(30) {
            viper::log!("pack: {} is piece {:08X}, model {:016X}", i.label, i.hash, i.model);
        }
        Ok(Flow::Stop)
    });
}

/// Finds the packs and puts the hooks in, if there are any. Called when the mod is loaded.
pub fn start() {
    if LOADER_REAL.load(Relaxed) != 0 {
        return;
    }
    if let Some(done) = crate::merge::carry_out() {
        match &done {
            Ok(what) => viper::log!("pack: merged: {what}"),
            Err(why) => viper::log!("pack: NOT merged: {why}"),
        }
        MERGED.store(alloc::boxed::Box::into_raw(alloc::boxed::Box::new(done)), Release);
    }
    viper::log!("pack: room for packs with cloth: chosen {:?}, made by viper_pack_slots.dll {:?}", crate::limits::setting(), helper());
    let found = find();
    if found.is_empty() {
        viper::log!("pack: none in {}", archive::DIR);
        return;
    }
    PACKS.store(alloc::boxed::Box::into_raw(alloc::boxed::Box::new(found)), Release);
    // Known before a save is read, as it may hold one of them.
    for i in items() {
        guard::know(i.hash, guard::EMPTY_PIECE);
        guard::stand_in(i.hash, guard::EMPTY_PIECE);
    }
    let (base, size) = (hooks::game_base(), hooks::game_size());
    // SAFETY: the bytes are checked first; each stand-in runs the real function.
    let done = unsafe {
        [
            ("signature check", hooks::detour_prologue(base, size, VERIFY, &VERIFY_BYTES, on_verify as *const c_void, Some(&VERIFY_REAL))),
            ("table reading", hooks::detour_prologue(base, size, REREAD, &REREAD_BYTES, on_reread as *const c_void, Some(&REREAD_REAL))),
            ("pack loader", hooks::detour_prologue(base, size, LOADER, &LOADER_BYTES, on_loader as *const c_void, Some(&LOADER_REAL))),
        ]
    };
    let mut ok = true;
    for (what, r) in done {
        if let Err(e) = r {
            viper::log!("pack: {what} not in place: {e}");
            ok = false;
        }
    }
    WANTED.store(ok, Release);
    viper::log!("pack: {}", if ok { "will load with the game's own packs" } else { "will not be loaded" });
}

/// Whether a pack is still to come or in the game.
pub fn wanted() -> bool {
    WANTED.load(Acquire) && list().iter().any(|p| p.status.load(Acquire) != FAILED)
}

/// Whether every pack has been dealt with. Loads those that haven't been yet.
pub fn ready() -> bool {
    if WANTED.load(Acquire) && list().iter().any(Pack::waits) && game_packs_in() {
        load(IN_THE_GAME);
    }
    !list().iter().any(Pack::waits)
}

fn load(when: &str) {
    static LOADING: AtomicBool = AtomicBool::new(false);
    if LOADING.swap(true, AcqRel) {
        return;
    }
    for pack in list() {
        let was = pack.status.load(Acquire);
        if !matches!(was, NOT_YET | WAITS) {
            continue;
        }
        // The game looks a model's cloth up in every map it knows of, also in one that isn't in memory yet, and it
        // reads the maps once, while it starts. Later such a pack would crash it.
        if pack.cloth && IN_THE_GAME == when {
            viper::log!("pack: {} NOT loaded: it has cloth, and the game takes that only while it starts", pack.name);
            pack.status.store(FAILED, Release);
            continue;
        }
        pack.status.store(BUSY, Release);
        let t = sys::now_us();
        let (status, what) = steps(pack, was == WAITS);
        viper::log!("pack: {} {when}: {what} ({} ms)", pack.name, sys::now_us().saturating_sub(t) / 1000);
        pack.status.store(status, Release);
    }
    LOADING.store(false, Release);
}

fn steps(ours: &'static Pack, mounted: bool) -> (u32, String) {
    let no = |why: &str| (FAILED, alloc::format!("NOT loaded: {why}"));
    let Some(manager) = manager() else { return no("no pack manager") };
    if !mounted {
        let again = ours.again.load(Acquire);
        if again {
            viper::log!("pack: {}: cloth maps (taken, places) before it comes again: {:?}", ours.name, cloth_maps());
        }
        // An item must never take the place of one of the game's.
        if let Some(i) = ours.items.iter().find(|i| !again && stores::has_piece(i.hash)) {
            return no(&alloc::format!("the game has a piece {:08X} of its own ({})", i.hash, i.label));
        }
        viper::log!("pack: {}: no piece of the game has a number of ours (the empty piece is found: {})", ours.name, stores::has_piece(guard::EMPTY_PIECE));
        static FOLDER: AtomicBool = AtomicBool::new(false);
        if !FOLDER.load(Relaxed) {
            if let Err(e) = viper_rt::engine::files::mount_folder(POOL_DEVICE, DIR) {
                return no(&alloc::format!("the folder wasn't mounted: {e:?}"));
            }
            FOLDER.store(true, Relaxed);
        }
        if let Some((taken, most)) = pools::room().filter(|(taken, most)| taken >= most) {
            ours.no_room.store(POOLS, Release);
            return no(&alloc::format!("no place for one more pack: {taken} texture pools of {most}"));
        }
        // One place stays free, for a pack of the game that comes later.
        if ours.cloth && cloth_maps().is_none_or(|(taken, places)| taken + u32::from(!again) >= places) {
            ours.no_room.store(if cloth_maps().is_some() { CLOTH } else { 0 }, Release);
            return no(&alloc::format!("no place for one more pack with cloth (taken, places: {:?})", cloth_maps()));
        }
        if let Err(why) = mount_archive(ours) {
            return no(why);
        }
        let before = packs(manager).map_or(0, |p| p.1);
        // SAFETY: the game's own function with the arguments it passes for its own packs.
        let add: extern "system" fn(usize, *const u8, usize, usize, usize, usize) -> usize = unsafe { core::mem::transmute(game_addr(ADD)) };
        let r = add(manager, ours.device.as_ptr(), 0, 0, 0, 0);
        let Some((all, after)) = packs(manager) else { return no("the pack list is gone") };
        if r as u8 == 0 || after != before + 1 {
            return no("the game didn't add it");
        }
        let pack = all + before * PACK;
        // SAFETY: the pack just added; the game runs the same two on each of its own.
        let (read_setup, mount): (extern "system" fn(usize) -> u8, extern "system" fn(usize) -> u8) =
            unsafe { (core::mem::transmute(game_addr(READ_SETUP)), core::mem::transmute(game_addr(MOUNT))) };
        if read_setup(pack) == 0 {
            return no("setup2.xml wasn't read");
        }
        if mount(pack) == 0 || get::<u32>(pack + STATE) != Some(MOUNTED) {
            return no("the pack wasn't mounted");
        }
    }
    let Some(pack) = pack_at(manager, ours.prefix()) else { return no("the pack is gone from the list") };
    let Some(hash) = get::<u32>(pack + HASH) else { return no("the pack has no name") };
    // SAFETY: the game's own function, on a mounted pack.
    let execute: extern "system" fn(usize, u32) -> u8 = unsafe { core::mem::transmute(game_addr(EXECUTE_ALL)) };
    let r = unsigned(|| execute(manager, hash));
    let done = get::<u16>(pack + EXECUTED).unwrap_or(0);
    let modes = (get::<u32>(manager + 0x14c).unwrap_or(0), get::<u8>(manager + 0x151).unwrap_or(0));
    if done == 0 {
        return (WAITS, alloc::format!("its files wait (result {r}, manager {modes:?})"));
    }
    let mut found = None;
    archives(|number, object, path| {
        if path.starts_with(ours.prefix()) && path.ends_with(".rpf") {
            remember(object);
            let table = get::<usize>(object + 0x58).unwrap_or(0);
            viper::log!("pack: archive {number:X} at {object:X}, table {table:X}: {path}");
            if path.ends_with("_models.rpf") {
                found = Some(number);
            }
        }
    });
    let Some(number) = found else { return no("the model archive isn't open") };
    ours.models.store(number, Relaxed);
    // Without it the game would build the models from memory nothing was read into, and crash.
    if !can_stream(number) {
        return no("the game can't stream models from its folder");
    }
    (LOADED, alloc::format!("loaded, {} item(s), {done} changeset(s), manager {modes:?}", ours.items.len()))
}

type Build = extern "system" fn(usize, *mut usize, usize, usize, usize, usize, usize) -> usize;

/// Opens the pack's archive and mounts it, with the calls of the game's pack loader.
fn mount_archive(ours: &'static Pack) -> Result<(), &'static str> {
    let kept = ours.table.load(Acquire);
    if kept != 0 {
        remember(ours.archive.load(Acquire));
        // SAFETY: the game's function, on the table object below, which is never freed.
        unsafe {
            let unmount: extern "system" fn(usize) = core::mem::transmute(game_addr(UNMOUNT));
            unmount(kept);
        }
        return unsigned(|| mount_table(ours, kept));
    }
    let path = alloc::format!("{DIR}/{}.rpf\0", ours.name);
    // SAFETY: the game's functions and the live objects they return; arguments as the game's loader
    // passes them.
    unsigned(|| unsafe {
        let open: extern "system" fn(*mut usize, *const u8, usize) -> usize = core::mem::transmute(game_addr(OPEN));
        let mut archive = 0usize;
        open(&mut archive, path.as_ptr(), 0);
        if archive == 0 {
            return Err("the archive couldn't be opened");
        }
        remember(archive);
        let build: Build = core::mem::transmute(*((*(archive as *const usize) + 8) as *const usize));
        let mut table = 0usize;
        // The sixth argument has the archive keep its table (+0x58): an archive inside looks for it there.
        build(archive, &mut table, 0, 0, 0, 1, 0);
        if table == 0 {
            return Err("the archive's table or signature was refused");
        }
        mount_table(ours, table)?;
        ours.archive.store(archive, Release);
        ours.table.store(table, Release);
        Ok(())
    })
}

/// Mounts the table of an opened archive under the pack's name.
fn mount_table(ours: &'static Pack, table: usize) -> Result<(), &'static str> {
    // SAFETY: a live object of the game and its own method.
    let mounted = unsafe {
        let mount_as: extern "system" fn(usize, *const u8) -> u8 = core::mem::transmute(*((*(table as *const usize) + 0x3b8) as *const usize));
        mount_as(table, ours.device.as_ptr())
    };
    if mounted == 0 { Err("the archive wasn't mounted") } else { Ok(()) }
}

/// Cloth maps the game knows of, and how many it has room for.
fn cloth_maps() -> Option<(u32, u32)> {
    let store = game_addr(CLOTH_MAPS);
    Some((get::<u32>(store + 0x48)?, get::<u32>(store + 0x10)?))
}

/// Whether models can be streamed from archive `number`: the device its file is on must have a real
/// chunked read (method +0x230). A plain local device has `xor eax, eax; ret` there.
fn can_stream(number: u32) -> bool {
    let method = |object: usize, at: usize| get::<usize>(object).and_then(|vt| get::<usize>(vt + at)).filter(|&f| f != 0);
    let object = get::<usize>(game_addr(ARCHIVES))
        .and_then(|a| get::<usize>(a + 0x20))
        .and_then(|l| get::<usize>(l + (number as usize).checked_sub(FIRST)? * 8))
        .filter(|&o| o != 0);
    let Some(parent) = object.and_then(|o| get::<usize>(o + 0x10)).filter(|&p| p != 0) else { return false };
    let Some(last) = method(parent, 0x138) else { return false };
    // SAFETY: the game's own "device behind this one" method.
    let device = unsafe { core::mem::transmute::<usize, extern "system" fn(usize) -> usize>(last) }(parent);
    let read = if device == 0 { 0 } else { method(device, 0x230).unwrap_or(0) };
    let ok = read != 0 && get::<[u8; 3]>(read) != Some([0x31, 0xC0, 0xC3]);
    viper::log!("pack: archive {number:X} can{} be streamed from", if ok { "" } else { "NOT" });
    ok
}

/// For the log: the model archives whose table is in memory now.
pub fn table_state() -> String {
    let mut out = alloc::format!(
        "tables read again {} times, cloth maps (taken, places) {:?}, texture pools (taken, most) {:?}",
        REREADS.load(Relaxed),
        cloth_maps(),
        pools::room()
    );
    archives(|number, object, path| {
        if path.ends_with(".rpf") {
            out += &alloc::format!("; {path} {number:X}: table {:X}", get::<usize>(object + 0x58).unwrap_or(0));
        }
    });
    out
}
