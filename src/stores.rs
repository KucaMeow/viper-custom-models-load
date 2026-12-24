//! What the game has taken in: its store of clothing models, its registry of models, its clothing catalogue.
//! Only reads, but for `read_waiting`, which has the game finish its own queue.

use viper_rt::link::game_addr;

use crate::safe_mem::{try_read as get, valid_range};

/// The clothing store, and its fields.
const STORE: u32 = 0x0A92_E700;
const CAP: usize = 0x10;
const OBJECTS: usize = 0x38;
const POOL: usize = 0x80;
const BUCKETS: usize = 0x90;
const BUCKET_COUNT: usize = 0x98;
/// A pool entry: `{u64 key, u32 slot, u32 next}`.
const ENTRY: usize = 16;
const END: u32 = 0xFFFF_FFFF;
/// The model registry: `{u32 groups, u32 count, ptr}`; groups of 16 control bytes and 16 slots.
const REGISTRY: u32 = 0x09DC_62C8;
const GROUP: usize = 0x290;
const SLOT: usize = 0x28;
const EMPTY: u8 = 0x80;

struct Registry {
    groups: usize,
    array: usize,
}

impl Registry {
    fn new() -> Option<Self> {
        let head: usize = get(game_addr(REGISTRY))?;
        let groups = get::<u32>(head)? as usize;
        let array: usize = get(head + 8)?;
        (groups.is_power_of_two() && valid_range(array, groups * GROUP)).then_some(Self { groups, array })
    }

    fn has(&self, key: u64) -> Option<bool> {
        let mut g = ((key & 0xFFFF_FFFF) as usize >> 7) & (self.groups - 1);
        for _ in 0..self.groups {
            let group = self.array + g * GROUP;
            let marks: [u8; 16] = get(group)?;
            for (j, &mark) in marks.iter().enumerate() {
                if mark < EMPTY && get::<u64>(group + 16 + j * SLOT)? == key {
                    return Some(true);
                }
            }
            if marks.contains(&EMPTY) {
                return Some(false);
            }
            g = (g + 1) & (self.groups - 1);
        }
        Some(false)
    }
}

struct Store {
    cap: usize,
    objects: usize,
    pool: usize,
    buckets: usize,
    count: usize,
}

impl Store {
    fn new() -> Option<Self> {
        let at = game_addr(STORE);
        let s = Self {
            cap: get::<u32>(at + CAP)? as usize,
            objects: get(at + OBJECTS)?,
            pool: get(at + POOL)?,
            buckets: get(at + BUCKETS)?,
            count: get::<u32>(at + BUCKET_COUNT)? as usize,
        };
        (s.count > 0).then_some(s)
    }

    fn slot_of(&self, key: u64) -> Option<u32> {
        let mut e: u32 = get(self.buckets + (key % self.count as u64) as usize * 4)?;
        for _ in 0..self.cap {
            if e == END {
                return None;
            }
            let at = self.pool + e as usize * ENTRY;
            if get::<u64>(at)? == key {
                return get(at + 8);
            }
            e = get(at + 12)?;
        }
        None
    }
}

/// The game's "read the registry files that wait": it runs only in the game's loading phases, so
/// files of a pack loaded later stay in the queue. Does nothing when none wait.
const READ_WAITING: u32 = 0x058E_E0C0;
const FILES_WAIT: u32 = 0x0875_B588;
/// "Finish the files in the queue" and the list that keeps the memory of the finished ones: the pair
/// the game's own loading phase uses. A registry file is used where it was read, so with no list to
/// keep it the game stops on its own check (seen 2026-12-23 when only `READ_WAITING` was called).
const FINISH_QUEUE: u32 = 0x01D7_26D0;
const KEEPERS: u32 = 0x078A_9780;

/// Has the game read the registry files our pack put in its queue. On the game's thread only.
pub fn read_waiting() {
    if get::<u8>(game_addr(FILES_WAIT)) != Some(1) || get::<[u8; 2]>(game_addr(READ_WAITING)) != Some([0x80, 0x3D]) {
        return;
    }
    if get::<[u8; 4]>(game_addr(FINISH_QUEUE)) != Some([0x41, 0x57, 0x41, 0x56]) {
        return;
    }
    // Rows in the registry's five tables.
    let rows = || {
        let head: usize = get(game_addr(REGISTRY)).unwrap_or(0);
        [0usize, 1, 2, 3, 4].map(|i| get::<u32>(head + i * 16 + 4).unwrap_or(0))
    };
    let before = rows();
    // SAFETY: the game's own functions, in the order its loading phase runs them; the list is the
    // game's. A file it can't read is dropped. The second finds an empty queue and clears the flag.
    unsafe {
        let finish: extern "system" fn(usize) = core::mem::transmute(game_addr(FINISH_QUEUE));
        finish(game_addr(KEEPERS));
        let f: extern "system" fn() = core::mem::transmute(game_addr(READ_WAITING));
        f();
    }
    viper::log!("registry: the game read the waiting files, rows {before:?} -> {:?}", rows());
}

/// Whether the game's model registry has a row for `id`.
pub fn in_registry(id: u64) -> bool {
    Registry::new().and_then(|r| r.has(id)).unwrap_or(false)
}

/// The loaded object of model `id`: `None` if the clothing store doesn't know it, 0 if not loaded.
pub fn object_of(id: u64) -> Option<usize> {
    let store = Store::new()?;
    get(store.objects + store.slot_of(id)? as usize * 8)
}

/// The clothing catalogue: a hash table of pieces (`{u32 hash, u32 record, u32 1}` keys in groups
/// of 16 behind 16 control bytes) and an array of records.
const PIECES: u32 = 0x0AB5_66C0;
const GROUPS_N: usize = 0x18;
const GROUPS: usize = 0x20;
const PIECE_GROUP: usize = 0xD0;
const KEY: usize = 12;

/// Whether the catalogue has a piece `hash`.
pub fn has_piece(hash: u32) -> bool {
    find_piece(hash).unwrap_or(false)
}

fn find_piece(hash: u32) -> Option<bool> {
    let at: usize = get(game_addr(PIECES))?;
    let n = (get::<u32>(at + GROUPS_N)? & 0x0FFF_FFFF) as usize;
    let groups: usize = get(at + GROUPS)?;
    if !n.is_power_of_two() {
        return None;
    }
    let mut g = (hash as usize >> 7) & (n - 1);
    for _ in 0..n {
        let group = groups + g * PIECE_GROUP;
        let marks: [u8; 16] = get(group)?;
        for (j, &mark) in marks.iter().enumerate() {
            if mark < EMPTY && get::<u32>(group + 16 + j * KEY)? == hash {
                return Some(true);
            }
        }
        if marks.contains(&EMPTY) {
            return Some(false);
        }
        g = (g + 1) & (n - 1);
    }
    Some(false)
}
