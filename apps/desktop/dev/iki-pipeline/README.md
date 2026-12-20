# Iki pipeline (dev)

Tools that built `characters/makima/model/Makima.iki` from her reference picture. The why and the full
procedure are in [`docs/IKI.md`](../../../../docs/IKI.md).

Needs an Iki checkout built once (`pnpm install && pnpm -r --filter './packages/*' build`) and
`IKI_REPO=/path/to/iki` (default `../iki` from the working directory). Run from the character folder
(`characters/<id>`); iki's MCP tools only write inside their working directory.

| Script | What it does |
|---|---|
| `call.mjs <cwd> <tool> <args.json\|json>` | Calls one tool on iki's MCP server over stdio (`--list` lists them) |
| `refs.mjs` / `crop.mjs` | Reference crops and plain crops |
| `overlay.mjs` | Reference \| model \| 50 % blend at a matched scale (chin aligned) |
| `split-arms.mjs <cut-body> <arms.json> <out>` | Splits painted arms off the cut body into `arm_L/R`, fills the torso under the sleeves |
| `despill-layer.mjs`, `despill.mjs` | Remove chroma-key green spill from lip layers / the keyed mouth |
| `strip-pale.mjs` | Remove shirt/backdrop-coloured slivers from hair layers |
| `despeckle.mjs <png> [minPx]` | Drop isolated fragments |
| `add-legs.mjs <model.iki> <hipY> <footY>` | Adds `ParamLegShift` (hip shift, relaxed knee, planted feet) to the body mesh |
| `defringe.mjs <picture> <layer>…` | Unmix each edge pixel against what the picture shows just outside it (backdrop, braid, shirt): removes the light halo ("white border") and coloured rims |
| `strip-neutral.mjs <hair.png> <minY> <body.png>` | Moves dark collar strokes that touch the body (within 2 px) from hair layers into the body; drops other shirt-coloured strokes |
| `restore-visible.mjs <final> <picture> <box>` | Body = picture wherever the picture shows body beside the locks; backdrop and hair (braid behind the body) made transparent, outline edges unmixed |
| `repaint-under-hair.mjs <final> <box> [dilate] ["x1,y1,x2,y2;!…"]` | Repaints the body under the hair drawn in front of it (harmonic fill, clean silhouette, pinholes and islands removed) and inks the hidden collar/shoulder outlines given as segments (`!` = silhouette edge, air above) |
| `trim-shoulders.mjs <body> "x1,y1,x2,y2;…"` | Clips the torso corner above each shoulder outline (it shows as a pale "ear" when an arm lifts) and inks the outline |
| `armpit-patch.mjs <model.iki> <rest.png> <lifted.png> <x,y,w,h> <yArm> <yTorso> [side] [r,g,b] [--param=..] [--near=..] [--far=..] [--id=..] [--gap]` | Paints the armpit or shoulder gap a moving arm uncovers (from render_poses crops), ending in a crease line; collapses to nothing at rest via a warp keyform, so the rest pose stays exactly the picture. `--gap` uses the actual transparent gap in the lifted render and grows from the torso side; flags set the driven parameter, keyform values and part id |
| `despeck-edges.mjs <model.iki> [--dry]` | Recolours lone light pixels on the alpha edge of dark paint (the last of a light-backdrop "white border" on trousers or hair) to their dark neighbours; areas of light paint and the face's features are never touched, alpha kept |
| `tone-part.mjs <model.iki> <partId> <gR,gG,gB>` | Scales one painted part's skin pixels by per-channel gains (the ratio of two arms' median skin from render_poses), so a part painted from another picture swaps in without a colour jump; outlines and non-skin paint untouched |
| `clap-hand.mjs <Cheng clap-hand.png> <model.iki> <side> <startRow> <out.png> [r,g,b]` | Builds a flat, fingers-together clap hand for one forearm crop from Cheng Xiaoshi's painted hand (with Cheng's painted cuff cropped off), recoloured to this character's skin and lined up on the wrist axis |
| `pose-clap.mjs <model.iki>` | Prepares the elbow ranges and the reach and depth parameters. Clears old palm and contact patches before a full rebuild |
| `palm-swap.mjs <model.iki> ParamClapPalm 0 --startL=… --startR=… --handL=… --handR=…` | Creates straight palm twins with the width of each wrist matched to its forearm |
| `clap-solve.mjs <model.iki> --startL=… --startR=… --shoulderL=… --shoulderR=… --swingL=… --swingR=… --sep=… --wristY=… --lean=12.4` | Splits the mesh at the wrist, aims each forearm, turns the hand and adds the wave transition. Add `--shoulders=reze` for Reze |
| `wave-front.mjs <model.iki>` | Run after `clap-solve.mjs` to place an open palm in front of the upper arm and hair, aligned to the same wrist |
| `texture-cleanup.mjs` | Removes embedded textures no part references and remaps part texture indices. Used by `pose-clap.mjs`, `palm-swap.mjs` and `armpit-patch.mjs` so repeated rebuilds do not accumulate unused textures |
| `elbow-in.mjs <model.iki> [max=170]` | Lets each forearm fold inward to `max`° (the rig stops at 90°, level across the waist) at the same degrees-per-unit, so existing poses are unchanged; gestures.ts then uses think_chin-fold / facepalm-fold, the hand to the face |
| `fill-under.mjs <model.iki> <target> <coverIds> [grow=3]` | Refills the target layer's pixels that the matching parts cover at rest (grown by `grow`) with a harmonic fill of the target's own paint: clean lids under the eyes (`face`, `eye_?,iris_?,lash_?,lash_lower_?,glasses`) and a clean neck under the jaw (`body`, `face`); cover ids are comma-separated with `?`/`*` wildcards, shown on blinks and head turns |
| `add-prop.mjs <model.iki> <prop.png> <partId> <param> <cx,cy,w> <order> [deformer]` | Adds a held prop (Rize's book) as a painted part shown by its own 0..1 parameter (opacity), placed in canvas px at the gesture's peak; a gesture brings it in while the hands hold it |
| `clear-box.mjs <layer> <box>`, `strip-backdrop.mjs <layer>…` | Clear fill that sticks out past a hidden outline; drop light bluish backdrop kept between hair strands |
| `despeck-dark.mjs <layer> <box> [maxPx=12]` | Recolours small dark specks (≤ maxPx, ringed by light cloth) with the surrounding cloth; long outlines are untouched |
| `extend-arms.mjs <model.iki> [max=150] [elbowMin=-170]` | Extends shoulder rotation to `max` and lets the elbow open to `elbowMin` (same slope), for a raised-hand wave |
| `fill-holes.mjs`, `fill-under-hair.mjs` | Close holes in the body under hair; grow collar/neck under the locks so head motion reveals cloth, not gaps |
| `assemble-makima.sh` | The whole Makima build: split arms, clean, defringe, rig lossless, add the leg warp, extend the arm ranges |
| `hair-iou.mjs`, `hair-tol.mjs` | Hair-mask IoU, 2 px tolerance metric, largest mismatch blob, diff map |

`makima.landmarks.json` and `makima.arms.json` are the final landmarks (1.62× picture, chin at 550, 517)
and arm outlines.

`assemble-reze.sh` rebuilds Reze from her local PSD with the Reze landmarks and arm outlines.
It uses Python with `psd-tools` and Pillow to flatten the visible layers and extract the source
mouth interior. It cuts the white flower and reaching hand from `source/Flower-offer.png`.
Use `--reuse-cut` after reviewing an existing cut in `iki-char/cut/`.
See [Reze's build and verification](../../../../docs/IKI.md#reze).

`assemble-rize.sh` rebuilds Rize from her local full-body PSD. `prepare-rize.py` isolates the
spectacle frame and keys her painted mouth. `pose-rize.mjs` binds the frame to the eye warps,
sets the hand contact, and adds the ghoul eye tint over the original art. Use `--cut-only` to
inspect a fresh cut or `--reuse-cut` to rebuild from one already reviewed.
See [Rize's build and verification](../../../../docs/IKI.md#rize).

`assemble-cheng.sh` rebuilds Cheng Xiaoshi from his full-body PSD. The Cheng landmarks and
arm outlines record the hair spikes, eye contours, and raglan seams. `pose-cheng.mjs` ties the
sleeve roots to the torso and brings the painted palms together for the photo dive.
See [Cheng Xiaoshi's build and verification](../../../../docs/IKI.md#cheng-xiaoshi).

`assemble-lu.sh` rebuilds Lu Guang from his local full-body PSD. The Lu landmarks trace
the silver fringe and the locks in front of his ears. `pose-lu.mjs` uses the original
sleeve and hand paint for the study, folded arms and hand-to-chin poses.
See [Lu Guang's build and verification](../../../../docs/IKI.md#lu-guang).

`pose-clap.mjs`, `palm-swap.mjs` and `armpit-patch.mjs` prune unreferenced embedded textures
when they remove old generated parts, so the steps can be rerun on the same rig without
texture accumulation. The wave rebuild also prunes the previous hand texture.

For the build order, per-character settings, patch coordinates and motion checks, see
[Clap for Makima, Reze and Rize](../../../../docs/IKI.md#clap-for-makima-reze-and-rize).
