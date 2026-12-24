# pack_model: .glb models become wardrobe items in a pack

Makes wardrobe items of any kind (masks, T-shirts, trousers, glasses ...) with their own model, textures and catalogue entry, any number of them in one pack. Nothing in a pack
points at an item of the game.

## Use
    set SIXNG_GAME=<your game folder>
    python tools/pack_model.py new    out/viper_masks.rpf plague.glb plaguemask_viper_000 --kind masksnovelty_m --name "Plague mask" --yaw 180
    python tools/pack_model.py add    out/viper_masks.rpf joker.glb jokermask_viper_000 --kind masksnovelty_m --name "Joker mask"
    python tools/pack_model.py add    out/viper_masks.rpf shirt.glb tee_mb1_viper_000 --kind tshirtcrewneck_m --body mb --place keep
    python tools/pack_model.py kinds jeans
    python tools/pack_model.py list   out/viper_masks.rpf
    python tools/pack_model.py remove out/viper_masks.rpf jokermask_viper_000
    python tools/pack_model.py merge  out/all_in_one.rpf out/viper_masks.rpf out/santa_hat.rpf   (the old packs stay; use the new one instead of them)

`new` refuses a pack that exists, `add` one that doesn't. `add` keeps the other items byte for byte.

| Argument | Meaning |
|---|---|
| pack | the archive. Its name (3 to 13 of a-z, 0-9, _) is part of its content: don't rename the files |
| model | `.glb`, or `.gltf` with its files beside it. One material; base colour, metal/roughness and normal maps are used |
| item | unique item name (a-z, 0-9, _); every id is a hash of it. Saves remember the item by it |
| `--name` | what the menu calls it (Latin letters) |
| `--credit` | author and licence; taken from the model file if it says so |
| `--kind` | what the item is: `<word>_m` or `<word>_f`; `kinds [word]` lists them. Decides slot, category, tags and what it hides |
| `--body` | build of the wearer: mr, mb, mo (man, big, old), fr, fb, fo (woman). Default: the regular one |
| `--place fit/keep` | seat the model where such items are, or leave it as it stands |
| `--bone` | hang the whole model on one bone. Without it: weights of the model, or the bone usual for the kind |
| `--yaw 180` | the model faces backwards |
| `--scale`, `--offset X Y Z` | correction of the place (metres; Y backwards, Z up) |
| `--max-texture` | largest texture side, 2048 |
| `--replace` | with `add`: make an item of the pack anew |

Needs Python 3.11 with numpy, and Pillow for pictures (inside Blender the add-on reads them instead). With `SIXNG_GAME` set and `external/SixNG` built, the result is also
decoded by that outside program and compared with the source. Without them that check is skipped, and says so.

## In Blender
`blender/am_packs.py` is the "Own items" panel: load any grown character, choose the kind, place the model, copy the movement
from the body, choose hidden body parts, add / replace / remove in a pack. It calls the modules of this folder.
Build with `python tools/build_addon.py`. The normal build holds game data and local paths: **do not share it**.

**Garment of the game** loads a game garment as a template with all its garment bones, or copies its movement to your own model.
**Movement** plays a clip of the game on the character with the garment's own programs, so folds and holes can be looked at before the game.
**Cloth and dirt** (in "Own items"): "Simulated cloth" uses the cloth of the game's garment the model takes its movement from; mark selected vertices
as Cloth or Hard, or paint it. "Dirt and liquids": as the game's items of the kind do, yes, or no; parts can stay clean.
Simulated cloth is not shown in the preview. Needs `data/garments.json`  and `data/rigs.zip`, see [Data](#data).

## Data
The packer needs five files in `tools/data/`. They are made from your own copy of the game, so they are not here and must never be shared or committed.
[SixNG](https://github.com/holdmysocks/SixNG) is all it takes, about 5 minutes the first time:

```sh
python tools/make_data.py --game "<game folder>" --sixng "<sixng.exe>"
```

| File | What it is |
|---|---|
| `kinds.json` | every kind of clothes for men and women: where it is worn, what it hides, what it goes with |
| `garments.json` | the same for every garment, and which cloths it has |
| `volumes.json` | the shapes that keep cloth out of the head and body, by kind |
| `rigs.zip` | the programs that move garments and bodies |
| `template_ped_standard.sys.bin` | the first page of a simple mask, which every model starts from |

The add-on does the same with its button **Make the data** and keeps the files in its models folder. A few places in the game's archives are of one
version of the game; if they don't fit, the tool says so.

## Result: two files, keep them together
| File | Holds |
|---|---|
| `<pack>.rpf` | `items.txt` (the list the mod reads), `setup2.xml`, `content.xml`, `changesets/models.meta`, `<pack>_models.rpf` (all models), `<pack>_items.zmt` (catalogue items), `<pack>_registry.zmt` and `<pack>_textures.zmt` (registry rows) |
| `<pack>.ttpf` | all textures |

Textures stay outside because the engine opens a texture pool with the disk device, never through an archive.
The game's own packs are laid out the same way. Put both files in `mods/viper_custom_packs_loader/packs/`; Custom packs loader
loads every pack there, and Appearance Menu shows the items on its Custom models page.
The archives are unsigned: the loader lets them through while it loads the packs.

## Limits
One material, at most 65,535 vertices. No fur or hair hiding; cloth and dirt only through the Blender add-on. Clothing that bends needs weights of
the game's bones; the Blender add-on copies them from the body. Put the build in the item name (`_mr1_`, `_fb1_`): the outside
decoder needs it to check the weights. A model without a colour texture
becomes one flat colour (the tool says so). Two packs can't hold the same item: the mod leaves the second one out.
Passing all checks means independent readers agree with us; only the game proves that the game takes it.

## Parts
| File | Job |
|---|---|
| `pack_model.py` | the command: all steps and the final checks |
| `glb_model.py` | reads the .glb or .gltf, seats the mesh on the head |
| `texture_build.py`, `gfx10_swizzle.py` | BC1/BC3/BC5 mips in the console's memory layout |
| `drawable_build.py` | the model resource |
| `ttpf_build.py` | the texture pool |
| `pso_build.py`, `pso_schemas.json` | catalogue item and registry files |
| `rpf9_flat.py` | archive writer: resources and plain files (`python tools/rpf9_flat.py` = self-test) |
| `pso_read.py`, `rpf9_pack.py` | readers used by the checks; name hashes |
| `images.py` | reads and resizes pictures |
| `make_data.py` | makes everything in `data/` from your copy of the game, with `build_kinds.py` and `build_rigs.py`; `gamedata.py` knows where it is |
| `build_addon.py` | puts the Blender add-on and this packer together; `--public` leaves out the game data |
| `build_rigs.py` | makes `data/rigs.zip`: the programs that move garment bones; run once per game version |
| `rig_play.py` | runs those programs for the preview in Blender (GPL, after SixNG) |
| `data/` | the kinds table, a model page and an archive section taken from the local install. **Do not share** |

Older experiments, not used here: `build_mask_rpf.py`, `encode_drawable.py`, `pack_catalog.py`, `pack_drawable.py`, `pack_item.py`.
Formats: `notes/research/clothing-native-pack.md`, `notes/research/drawable-dictionary-spec.md`.
