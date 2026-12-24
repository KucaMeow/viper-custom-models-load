# Asking the loader from another mod

The loader answers over VIper's exports. The package is `viper_custom_packs_loader`, the version of the answers is 1.
Every answer begins with that version: with another one, don't read on.

| Export | Arguments | Answer after the version |
|---|---|---|
| `packs` | first line wanted (0) | number of packs, next line, lines |
| `items` | first line wanted (0) | number of items, next line, lines |
| `room` | none | packs with cloth or fur that fit (-1: not known), packs left out |
| `open` | none | nothing; the loader's window opens. Close your own menu first, and call this a moment later |

An answer holds 4 KB at most, so a list comes in parts. Ask again from "next line" until it is the number of lines.
Lines are parted by `\n`, their fields by a tab:

- `packs`: name, number of items, state (text for the player)
- `items`: item (8 hex digits), `1` if all of it is in the game or else `0`, pack, base name, label, author and licence

The label may have any letters; take the base name if you can't draw them. Items are in the game's catalogue like its own:
put one on as you would any other. Don't offer items with `0`: the game hasn't loaded all of them.

```rust
let a = g.call_export("viper_custom_packs_loader", "items", &Args::new().with(0i64))?;
let (version, count, next, lines) = (a.int(0), a.int(1), a.int(2), a.str(3));
```

Without the loader the call fails with `NoSuchExport`. Appearance Menu's `src/pack_loader.rs` is a whole example.
