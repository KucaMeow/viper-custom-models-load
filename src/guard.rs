//! Keeps saves that hold custom pieces loadable.
//!
//! A save names a custom piece by its hash, but the mod makes those pieces only once the game
//! runs. Every piece lookup goes through one small function (RVA 0x65FB0: table number in `cl`,
//! hash in `edx`); it is replaced here by the same code that first asks whether the hash is a custom
//! piece not made yet, and then looks up its base instead. The pieces and their bases are kept in
//! `pieces.txt` in the mod's folder, read when the mod is loaded, before any save.
//!
//! Another mod may have replaced the function in the same way (Appearance Menu does, for pieces of its own): then
//! this one goes in front of it, and hands its answer on.

use alloc::string::String;
use alloc::vec::Vec;
use core::ffi::c_void;
use core::sync::atomic::{AtomicBool, AtomicU32, AtomicU64, AtomicUsize, Ordering};
use Ordering::Relaxed;

use viper_rt::hooks;
use viper_rt::sys;

const WRAPPER: u32 = 0x0006_5FB0;
const WRAPPER_BYTES: [u8; 17] = [0x0f, 0xb6, 0xc1, 0x48, 0x8d, 0x0c, 0x40, 0xc1, 0xe1, 0x04, 0x48, 0x03, 0x0d, 0xff, 0x06, 0xaf, 0x0a];
/// The tables (0x30 bytes each; number 0 is the pieces), and the lookup itself.
const TABLES: u32 = 0x0AB5_66C0;
const LOOKUP: u32 = 0x03E2_4460;
pub const FILE: &str = "pieces.txt";
/// What a save that holds an item of a pack gets while that isn't loaded: an empty piece of the game (no
/// model, no textures).
pub const EMPTY_PIECE: u32 = 0xC91C_E06D;

static TABLES_AT: AtomicUsize = AtomicUsize::new(0);
static LOOKUP_AT: AtomicUsize = AtomicUsize::new(0);
/// Another mod's replacement of the function, if it was there first.
static BEFORE: AtomicUsize = AtomicUsize::new(0);
static HOOKED: AtomicBool = AtomicBool::new(false);
const MOST: usize = 2048;
/// Places of `INDEX`, a power of two well above `MOST`.
const PLACES: usize = 8192;
#[allow(clippy::declare_interior_mutable_const)]
const ZERO: AtomicU32 = AtomicU32::new(0);
static HASHES: [AtomicU32; MOST] = [ZERO; MOST];
static BASES: [AtomicU32; MOST] = [ZERO; MOST];
/// Where each hash is in the lists, plus one; 0 is a free place. The game asks for pieces all the time.
static INDEX: [AtomicU32; PLACES] = [ZERO; PLACES];
static SAID: AtomicU32 = AtomicU32::new(0);

/// How many custom pieces are known: with none, lookups go straight on.
static COUNT: AtomicU32 = AtomicU32::new(0);
/// When the parts of each were last looked for, in milliseconds.
static ASKED: [AtomicU64; MOST] = [const { AtomicU64::new(0) }; MOST];
/// Whether each known piece has been found in the game's tables: then lookups go straight on.
static MADE: [AtomicU32; MOST] = [ZERO; MOST];

#[unsafe(naked)]
unsafe extern "system" fn wrapper() {
    core::arch::naked_asm!(
        "push rcx",
        "movzx eax, cl",
        "lea rcx, [rax + rax*2]",
        "shl ecx, 4",
        "mov rax, qword ptr [rip + {tables}]",
        "add rcx, qword ptr [rax]",
        "mov eax, dword ptr [rip + {count}]",
        "test eax, eax",
        "jz 2f",
        // Everything the game might keep in registers across the lookup is kept.
        "push rcx",
        "push rdx",
        "push r8",
        "push r9",
        "push r10",
        "push r11",
        "sub rsp, 0x80",
        "movdqu xmmword ptr [rsp + 0x20], xmm0",
        "movdqu xmmword ptr [rsp + 0x30], xmm1",
        "movdqu xmmword ptr [rsp + 0x40], xmm2",
        "movdqu xmmword ptr [rsp + 0x50], xmm3",
        "movdqu xmmword ptr [rsp + 0x60], xmm4",
        "movdqu xmmword ptr [rsp + 0x70], xmm5",
        "call {fix}",
        "movdqu xmm0, xmmword ptr [rsp + 0x20]",
        "movdqu xmm1, xmmword ptr [rsp + 0x30]",
        "movdqu xmm2, xmmword ptr [rsp + 0x40]",
        "movdqu xmm3, xmmword ptr [rsp + 0x50]",
        "movdqu xmm4, xmmword ptr [rsp + 0x60]",
        "movdqu xmm5, xmmword ptr [rsp + 0x70]",
        "add rsp, 0x80",
        "pop r11",
        "pop r10",
        "pop r9",
        "pop r8",
        "pop rdx",
        "pop rcx",
        "mov edx, eax",
        "2:",
        "mov rax, qword ptr [rip + {before}]",
        "test rax, rax",
        "jnz 3f",
        // The table in rcx; what it came with isn't needed any more.
        "add rsp, 8",
        "jmp qword ptr [rip + {lookup}]",
        "3:",
        "pop rcx",
        "jmp rax",
        tables = sym TABLES_AT,
        count = sym COUNT,
        fix = sym fix,
        lookup = sym LOOKUP_AT,
        before = sym BEFORE,
    );
}

/// The number of a known piece.
fn known(hash: u32) -> Option<usize> {
    let mut at = hash as usize % PLACES;
    loop {
        let i = INDEX[at].load(Ordering::Acquire).checked_sub(1)? as usize;
        if HASHES[i].load(Relaxed) == hash {
            return Some(i);
        }
        at = (at + 1) % PLACES;
    }
}

/// The hash to look up: a custom piece's base while the piece isn't made yet.
extern "system" fn fix(table: usize, hash: u32) -> u32 {
    let Some(i) = known(hash) else { return hash };
    if MADE[i].load(Relaxed) != 0 {
        return hash;
    }
    // SAFETY: the address of the game's table pointer, set when the hook was put in.
    let pieces = unsafe { *(TABLES_AT.load(Relaxed) as *const usize) };
    if table != pieces {
        return hash;
    }
    // The game's own lookup: is the piece there, with all that belongs to it?
    // SAFETY: the original function, on the table it was called for.
    let find: extern "system" fn(usize, u32) -> usize = unsafe { core::mem::transmute(LOOKUP_AT.load(Relaxed)) };
    if find(table, hash) != 0 && complete(i, hash) {
        MADE[i].store(1, Relaxed);
        viper::log!("guard: custom piece {hash:08X} is in the game now");
        return hash;
    }
    let base = BASES[i].load(Relaxed);
    if SAID.fetch_add(1, Relaxed) < 5 {
        viper::log!("guard: custom piece {hash:08X} isn't made yet: its base {base:08X} is used");
    }
    base
}

/// For a new session: none of the pieces is taken to be there until it is seen again.
pub fn not_made_yet() {
    for m in &MADE {
        m.store(0, Relaxed);
    }
}

/// Whether the parts of a piece of our packs are in; asked at most every 50 ms, as it takes a while.
fn complete(i: usize, hash: u32) -> bool {
    let Some(item) = crate::pack::item(hash) else { return true };
    let now = sys::now_ms();
    if now.saturating_sub(ASKED[i].load(Relaxed)) < 50 {
        return false;
    }
    ASKED[i].store(now, Relaxed);
    crate::pack::missing_of(item).is_empty()
}

/// Changes what an already known piece is looked up as while it isn't made.
pub fn stand_in(hash: u32, base: u32) {
    if let Some(i) = known(hash) {
        BASES[i].store(base, Relaxed);
    }
}

/// Remembers a custom piece and its base, lazily installing the `+0x65FB0` hook on first piece.
pub fn know(hash: u32, base: u32) {
    if known(hash).is_some() {
        return;
    }
    let i = COUNT.load(Relaxed) as usize;
    if i < MOST {
        BASES[i].store(base, Relaxed);
        HASHES[i].store(hash, Relaxed);
        let mut at = hash as usize % PLACES;
        while INDEX[at].load(Relaxed) != 0 {
            at = (at + 1) % PLACES;
        }
        INDEX[at].store(i as u32 + 1, Ordering::Release);
        COUNT.store(i as u32 + 1, Relaxed);
        ensure_hooked();
    } else {
        viper::log!("guard: no room for {hash:08X}: {MOST} custom pieces is the most");
    }
}

/// Installs the `+0x65FB0` (`ItemDef`) detour lazily ONLY when at least 1 custom piece exists.
/// Leaving `+0x65FB0` pristine when `0` custom pieces are known guarantees zero prologue-check
/// conflicts with `bbc_mods.dll` / VISF (`intimacy` validates `+0x65FB0` entry bytes!).
fn ensure_hooked() {
    if COUNT.load(Relaxed) == 0 || HOOKED.load(Ordering::Acquire) {
        return;
    }
    let base = hooks::game_base();
    if base == 0 {
        return;
    }
    TABLES_AT.store(base + TABLES as usize, Relaxed);
    LOOKUP_AT.store(base + LOOKUP as usize, Relaxed);
    if HOOKED.swap(true, Ordering::AcqRel) {
        return;
    }
    // SAFETY: the function is in the game's image.
    let now = unsafe { core::ptr::read_unaligned((base + WRAPPER as usize) as *const [u8; 14]) };
    let r = if let Some(other) = jump_to(&now) {
        BEFORE.store(other, Ordering::Release);
        let ours = jump(wrapper as *const () as usize);
        // SAFETY: only where the jump of the other mod goes is changed, and it is gone to from ours.
        unsafe { hooks::patch_bytes(base, hooks::game_size(), WRAPPER, &now, &ours, true) }.map(|_| "in front of another mod's")
    } else if now[..] != WRAPPER_BYTES[..14] {
        Err(alloc::format!("changed by another mod: {now:02X?}"))
    } else {
        // SAFETY: the bytes are checked before the function is changed; the old code is never run again.
        unsafe { hooks::detour_prologue(base, hooks::game_size(), WRAPPER, &WRAPPER_BYTES, wrapper as *const c_void, None) }
            .map(|_| "the game's own")
    };
    let n = (0..MOST).filter(|&i| HASHES[i].load(Relaxed) != 0).count();
    match r {
        Ok(what) => viper::log!("guard: piece lookups watched, {what} ({n} custom pieces known)"),
        Err(e) => {
            HOOKED.store(false, Ordering::Release);
            viper::log!("guard: not in place: {e}");
        }
    }
}

/// `jmp qword ptr [rip]` and the address: how VIper's hooks replace a function.
fn jump(to: usize) -> [u8; 14] {
    let mut b = [0; 14];
    b[..2].copy_from_slice(&[0xFF, 0x25]);
    b[6..].copy_from_slice(&(to as u64).to_le_bytes());
    b
}

fn jump_to(b: &[u8; 14]) -> Option<usize> {
    let to = u64::from_le_bytes(b[6..].try_into().ok()?) as usize;
    (jump(to) == *b).then_some(to)
}

/// The text of the file: one `hash base` pair a line, in hex.
pub fn text() -> String {
    let mut s = String::new();
    for i in 0..MOST {
        let h = HASHES[i].load(Relaxed);
        if h != 0 {
            s.push_str(&alloc::format!("{h:08X} {:08X}\n", BASES[i].load(Relaxed)));
        }
    }
    s
}

/// Reads `pieces.txt` and installs the `+0x65FB0` hook ONLY if custom pieces exist.
/// Called AFTER `bbc_host::install()` so VISF / `bbc_mods.dll` always sees pristine `+0x65FB0` bytes.
pub fn start() {
    let base = hooks::game_base();
    if base != 0 {
        TABLES_AT.store(base + TABLES as usize, Relaxed);
        LOOKUP_AT.store(base + LOOKUP as usize, Relaxed);
    }
    let dir = sys::exe_dir();
    let path = sys::WidePath::join(&[&dir], &alloc::format!("mods\\viper_custom_packs_loader\\{FILE}"));
    if let Some(bytes) = sys::read_file(&path, 1 << 16) {
        for line in String::from_utf8_lossy(&bytes).lines() {
            let w: Vec<u32> = line.split_whitespace().filter_map(|x| u32::from_str_radix(x, 16).ok()).collect();
            if let [h, b] = w[..] {
                know(h, b);
            }
        }
    }
    if COUNT.load(Relaxed) == 0 {
        viper::log!("guard: piece lookups idle (0 custom pieces known; +0x65FB0 left pristine)");
    } else {
        ensure_hooked();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    extern "system" fn lookup(table: usize, hash: u32) -> usize {
        table ^ hash as usize
    }

    extern "system" fn other(table: u8, hash: u32) -> usize {
        usize::from(table) << 32 | hash as usize
    }

    /// The code in assembly, called as the game does: alone, and in front of another mod's.
    #[test]
    fn the_wrapper_goes_on_to_the_right_place() {
        assert_eq!((jump_to(&jump(0x1234_5678_9ABC)), jump_to(&[0x90; 14])), (Some(0x1234_5678_9ABC), None));
        static TABLE: AtomicUsize = AtomicUsize::new(0x10_0000);
        TABLES_AT.store(&TABLE as *const _ as usize, Relaxed);
        LOOKUP_AT.store(lookup as *const () as usize, Relaxed);
        // SAFETY: the wrapper has this form.
        let call: extern "system" fn(u8, u32) -> usize = unsafe { core::mem::transmute(wrapper as *const ()) };
        for count in [0, 1] {
            // With one piece known `fix` is called as well; the hash isn't known, so it stays.
            COUNT.store(count, Relaxed);
            BEFORE.store(0, Relaxed);
            assert_eq!(call(2, 0x77), (0x10_0000 + 0x60) ^ 0x77);
            BEFORE.store(other as *const () as usize, Relaxed);
            assert_eq!(call(2, 0x77), 2 << 32 | 0x77);
        }
        // A known piece that the game doesn't have yet is looked up as its base.
        BASES[0].store(0xBA5E, Relaxed);
        HASHES[0].store(0x99, Relaxed);
        INDEX[0x99].store(1, Relaxed);
        SAID.store(5, Relaxed); // the log needs the game
        LOOKUP_AT.store(nothing as *const () as usize, Relaxed);
        assert_eq!(call(0, 0x99), 0xBA5E);
        LOOKUP_AT.store(lookup as *const () as usize, Relaxed);
        BEFORE.store(0, Relaxed);
        // Taken in by now: its own hash goes on.
        MADE[0].store(1, Relaxed);
        assert_eq!(call(0, 0x99), 0x10_0000 ^ 0x99);
        COUNT.store(0, Relaxed);
    }

    extern "system" fn nothing(_: usize, _: u32) -> usize {
        0
    }
}
