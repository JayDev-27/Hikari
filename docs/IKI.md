# Iki characters in Hikari: what went wrong, what works, how to ask for it

Hikari can render characters made with [Iki](https://github.com/zeikar/iki) (an open, MIT-licensed
alternative to Live2D whose auto-rigger turns role-separated layers into a rigged `.iki` model).
Makima is the first one (`characters/makima/model/Makima.iki`, `renderer: "iki"`). This page records
what failed on the way to a model that matches her reference, the pipeline that finally did, and how a
user or an AI agent should drive it.

## The short version

- **Cut, don't generate.** When a finished picture of the character exists, cut every part out of
  that picture (`cut_layers_from_illustration`). Image-model parts never match a reference: every
  generated version of Makima's hair was "close" and wrong.
- **Measure, don't eyeball.** Compare against the reference at the same scale (overlay, pixel diff)
  and at full size. Thumbnails hid a missing neck, small hands and a broken braid.
- **Check motion, not just the rest pose.** Render turns, tilts and the extreme combined pose; hidden
  parts of a single picture show up only when something moves.

## What went wrong (in order) and why

| Symptom the user saw | Real cause | Fix |
|---|---|---|
| "Looks like a ghost" | Generated eyes too small and thin-lashed; head proportions guessed | Redrew eyes; later replaced by the cut face |
| Arms attached to the neck | Iki's arm check assumes the shoulder row is 12 % down the body box; with a long neck that row is the collar, and its advice ("move the arm 197 px toward the body") was followed literally | Measured the real shoulder joints; reported upstream (see PR below) |
| Hair "fucked up", left side too big | Generated back hair was lopsided; side locks doubled a side curtain | Stopped generating hair; cut her real hair from the reference |
| Head too big / then too small | Face width misread (hair edge taken for the ears), then over-corrected | Measured the face from skin pixels; finally the whole figure is cut at one scale |
| Green fringe on the lips | The chroma-key leaves anti-aliased green under the key threshold | Despill the lip layers (clamp g to max(r, b)); reported upstream |
| No neck, small hands, short legs | Generated body and arm parts at their own proportions | Body, legs and arms cut from the reference too; arms split into movable layers |
| White border around trousers, shoes, hair | Edge pixels of the picture are part backdrop (light grey-blue); on a dark desktop that reads as a white rim | `defringe.mjs` unmixes each edge pixel against what the picture shows just outside it (backdrop, braid or shirt) |
| Left arm always up, right always bent | Renderer bug: gesture/lean offsets were added to the previous frame's value; iki's idle never resets the arm parameters, so they crept to their limits | `gestures.ts` restores each parameter's base before `IkiMotion.update` and adds offsets after (unit-tested over 600 frames) |
| Gestures felt robotic | Linear in/out, identical every time, dead-straight idle arms | Critically damped springs, smootherstep envelopes, ±10 % variation, relaxed elbows with slow sway, arms reacting to the weight shift, talking emphasis |
| Legs never move | Iki plants the legs by design (no leg rig) | Added `ParamLegShift`: a per-vertex warp on the body mesh (hips shift, relaxed knee bends, feet planted), animated by Hikari |
| Wave was a sideways swing, not a raised hand | Iki's auto-rig stops the shoulder at 32 and lets the elbow fold only toward the body | `extend-arms.mjs` keeps the same slope but lets the shoulder go to 150 and the elbow open to −170. `wave-raised` is her reference pose (shoulder 22, elbow about −158 with a forearm sway: elbow low beside the waist, forearm upright, hand at chin height; the forearm folds first). It replaces `wave` on models with those ranges (`resolveGesture`). With the shoulder barely lifted, no shoulder kink shows |
| Pale "ear" above the shoulder and dark ticks on the shirt when an arm lifts | split-arms leaves a torso corner above each sleeve root; tiny hair-tip and outline fragments sit on the cloth beside the parts that cover them at rest | `trim-shoulders.mjs` clips the torso above each shoulder outline (measured on the picture) and inks it; `despeck-dark.mjs` recolours dark bits of 12 px or less ringed by light cloth on the body and sleeves |
| Same gesture restarted by a burst of identical cues | `playMotion` restarted on every call | A gesture already playing is not restarted until 85 % of it has run. Verified in the app: three `wave` cues 0.4 s apart gave one start and two skips |
| Flecks and a light strip at the neck during 15–20° head tilts | The body under the side locks held smears, stray hair outlines, pinholes and a broken shoulder outline; tilts uncover it | `restore-visible.mjs` makes the visible body beside the locks equal to the picture (braid and backdrop transparent). `repaint-under-hair.mjs` repaints only what the front hair hides: harmonic fill, silhouette clipped to the cut, pinholes and islands removed, and hidden collar/shoulder lines measured on the picture and inked. Only layers drawn in front of the body count as hiding it; `hair_back` is behind it |

Upstream: the lip-set green spill and the long-neck shoulder row are fixed in
[zeikar/iki#71](https://github.com/zeikar/iki/pull/71) (open), with agent pitfalls added to the plugin's skills.
Until it is merged, keep running `despill-layer.mjs` on the lip layers and place long-necked arms by measurement.

## The pipeline that works (Makima)

Scripts live in `apps/desktop/dev/iki-pipeline/` (set `IKI_REPO` to an Iki checkout with
`pnpm install && pnpm -r --filter './packages/*' build` done). Workdirs (`characters/<id>/iki-char/`)
are git-ignored.

1. **One aligned picture.** Scale the reference so the *whole* figure, hands included, fits the
   1100 px canvas (Makima: 1.62×, chin at x 550, y 517) and paint it on a 1100×4096 backdrop.
2. **Landmarks from zoomed grids** (`view_illustration_grid`, zoom 2–6): parting, bangs edge, each side
   lock traced to its real tip, skull, `shellLower`, eye boxes, irises, nose, mouth corners.
   Mark every hair-coloured garment with `bodyOnly`: the black tie and trousers, the collar and the
   shirt's outline where it touches hair. Body seeds on arms, hands and both legs.
   (`makima.landmarks.json` is the final set.)
3. **Cut** with `mouthKeyed` / `mouthInterior` (a talking mouth placed on her drawn lips). Read every
   `CHECK` line and `preview-labels.png`; three rounds at most.
4. **Split the arms** off the cut body (`split-arms.mjs`, outlines in `makima.arms.json`): everything
   outside the arm–torso gap is arm; the torso under each sleeve is filled from the nearest light
   shirt pixel so a raised arm shows cloth, not a hole.
5. **Clean**: despill the lip layers, strip shirt/backdrop slivers out of hair layers, drop specks
   under 80 px (`despill-layer.mjs`, `strip-pale.mjs`, `despeckle.mjs`).
6. **Rig losslessly** (`auto_rig_from_layers` without `quantizeColors`: palette compression flips
   edge pixels and costs ~1 % hair accuracy) and add the leg warp (`add-legs.mjs`).
7. **Verify** (next section), then copy to `characters/<id>/model/<Name>.iki`.

Her signature moves (`characters/makima/character.json` `signatureMotions`, played when idle): **signature-clasp**
(hands folded low in front, head inclined, calm smile, eyes half-lowered: her composed stance),
**signature-smile** (head tilted, eyes closing into the smile) and **signature-bang** (arm out and down to about 30°, a small recoil,
smile; the hand stays open because the picture has no finger-gun drawing). A level arm runs past the narrow
stage window, so the bang stays diagonal.

Hikari side: `src/avatar/iki/IkiAvatar.ts` frames the drawn figure (measured once at rest), drives
mouth, gaze, expressions and the model's clips, adds the idle weight shift, and plays procedural
arm gestures (wave, point, shrug, clap, cross arms, think, facepalm, bow) on
`ParamArmL/R` and `ParamElbowL/R` when the model has no clip for them. Iki's elbow bends only toward the
body. After `extend-arms.mjs` it also opens the other way (to −170), so the forearm stands up from a low elbow
beside the waist, as in her wave reference (`wave-raised`). Without the extension the wave falls back to an outward swing.

In-app check: hot module reload swaps `Stage.tsx` but keeps the running avatar object on its old code.
Restart `pnpm dev` before judging a gesture change in the window.

## Reze

The reference is the visible composite of `characters/reze/source/Reze.psd`. The 448×1528 art
is resized to 923×3148 and placed at (4, 48) on the transparent 1100×4096 canvas. The source chin
at about (265, 220) lands at (550, 501). The PSD stores opaque paint just under full opacity.
`align-reze.mjs` sets source alpha values of 250–254 to 255 so the cutter can fill behind the
paint, while retaining the softer edge pixels.

With `IKI_REPO` set to a built Iki checkout, run these commands from the Hikari root.

```sh
uv run --no-project --with psd-tools bash apps/desktop/dev/iki-pipeline/assemble-reze.sh
# Run the clap steps from "Clap for Makima, Reze and Rize" IN PLACE on
# characters/reze/iki-char/Reze.iki before the cp below. The cp installs that
# processed rig, so the model keeps ParamClapReach/Depth/Palm and both palm twins.
cp characters/reze/iki-char/Reze.iki characters/reze/model/Reze.iki
node apps/desktop/scripts/sync-packs.mjs
```

- The cut uses `reze.landmarks.json`. The hidden `Speaking mouth` layer provides the painted
  interior, and the closed smile comes from the visible composite. The local
  `source/Flower-offer.png` is the attached pose reference. The build cuts the reaching arm,
  hand, and white flower from it as one layer.
- `reze.arms.json` follows the source contours at the armholes, sides of the shirt, and left
  hand where it touches the shorts. The cleanup restores the visible collar from the transparent
  cut and interpolates under hair drawn in front of the body. The atlas trim removes excess
  hidden cheek and hair fill after rigging, keeping the cheek and ear mesh intact. The fringe
  and locks follow the face where their edges touch, and the shoulder joints follow the shirt
  near the armholes. The ties fade away toward the free ends.
- The right elbow reaches +170° as well as −170° for the shy wave. Click Reze's body to play
  the flower offer. She lifts her hand, brings the grip into view and extends the white flower
  toward the viewer as her smile deepens. During the lean, the leg shift reduces the idle
  weight shift and the forearms pass behind the shorts.
- At rest, run `hair-tol.mjs <rest-head-1x.png> <picture.png> 280 20 480 600 reze <diff.png>`.
  On the 1100×4096 render the measured box has 97,725 reference hair pixels and 42 beyond
  2 px (0.043%, limit 0.5%). The full-size blend, face, hands and feet comparisons, dark
  motion renders and native stage captures are in the local `characters/reze/iki-char/qa/`.
- In a fresh `VITE_CHARACTER=reze pnpm dev` session, send `avatar.gesture` cues from the local
  WebSocket core on port 8765 and capture the stage window with `screencapture`. The flower
  offer ran once with three repeated cues during playback. The desktop test suite, typecheck
  and lint passed.

## Rize

Rize uses her full-body `characters/rize/source/Rize.psd`. The visible composite is scaled 2×
and placed at (−8, 46) on an 1100×4096 canvas. The source chin at about (279, 249) lands at
(550, 544). The original Live2D pack settings are in `characters/rize/source/character.live2d.json`.

With `IKI_REPO` set to a built Iki checkout, run these commands from the Hikari root.

```sh
uv run --no-project --with psd-tools bash apps/desktop/dev/iki-pipeline/assemble-rize.sh
# Run the clap steps from "Clap for Makima, Reze and Rize" IN PLACE on
# characters/rize/iki-char/Rize.iki before the cp below. The cp installs that
# processed rig, so the model keeps ParamClapReach/Depth/Palm and both palm twins.
cp characters/rize/iki-char/Rize.iki characters/rize/model/Rize.iki
node apps/desktop/scripts/sync-packs.mjs
```

- `rize.landmarks.json` records both lenses and the bridge, all five long lock tips, and
  the boundaries between the curls and the apron. `rize.arms.json` splits the sleeves from
  the bodice. The source's painted speaking mouth supplies the keyed mouth and interior.
- `refine-rize-layers.py` moves the original thin loops onto their respective locks, fills
  the cloth under the curls, and keeps the source linework at the sleeve cuts. The lower
  curls lag the head turn so they stay close to her shoulders.
- The spectacle frame follows both eye warps through head turns and the same head rotation
  through tilts. The glasses gesture rotates Rize's original arm to the bridge and raises
  the frame by 7 canvas pixels on contact. The timed reading gesture separates the hands,
  places the tilted book behind both grips, and turns her gaze down toward the pages.
- Click Rize's body for the ghoul reveal. She blinks into dark sclera and red irises, then
  blinks back. Both states use the PSD eye paint, with render-time tint and the same eye masks.
- The shoulder patches use the sleeve palette and were drawn from 18° lifts. The runtime
  uses `armLiftMax: 18`. The exact rest render before and after adding both patches had
  zero differing pixels. The exact hair comparison measured 55 of 244,482 pixels beyond
  2 px (0.022%, limit 0.5%). On the dark backdrop, the marked light-edge counts before and
  after cleanup were 34 → 33 at the belt, 5 → 5 at the cuff, and 4 → 2 at the shoe trim.
- The local `characters/rize/iki-char/qa/` folder contains the source overlays, dark-backdrop
  crops and native stage strips. Restart `VITE_CHARACTER=rize pnpm dev` and use the scripted
  WebSocket core at `ws://127.0.0.1:8765/ws` to capture signatures and generic gestures.
  The final scripted windows had zero `takes clicks` transitions and stayed inside the
  stage. Three extra ghoul cues and a competing head tilt produced one reveal.

## Cheng Xiaoshi

The visible `characters/cheng-xiaoshi/source/Cheng Xiaoshi.psd` composite is scaled by
about 1.90× to 1094×2918 and placed at (4, 46) on the transparent 1100×4096 canvas.
The source chin lands at about (550, 461). The previous pack is in
`characters/cheng-xiaoshi/source/character.live2d.json`.

With `IKI_REPO` set to a built Iki checkout, run these commands from the Hikari root.

```sh
uv run --no-project --with psd-tools bash apps/desktop/dev/iki-pipeline/assemble-cheng.sh
cp characters/cheng-xiaoshi/iki-char/Cheng.iki characters/cheng-xiaoshi/model/Cheng.iki
node apps/desktop/scripts/sync-packs.mjs
```

- `cheng.landmarks.json` records the spike tips, the bangs over the eyelids and the painted
  neck boundary. Its `bodyOnly` polygons keep the jacket panels, lining, and trousers with the
  body. The PSD supplies the keyed mouth and the interior.
- `refine-cheng-layers.py` returns stationary strands and lid creases to the face or hair,
  reattaches the original chin ink to the face, carries the neck shade behind the jaw, and
  restores the source paint at both sleeve cuts. Sleeve roots follow the jacket seam. The
  patches use the jacket fold palette and cover lifts to 18°. The shoulder seam opens by 23°
  in the render, so the pack caps it at 18°.
- Click Cheng's body for the photo dive. `pose-cheng.mjs` places the painted palms at chest
  height using the actual arm pivots. A brief sleeve foreshortening keeps the hands apart
  as they approach. The other signatures are an open grin with a sheepish head bob and a
  close raised-hand wink. The 1.48× idle tempo and 0.78 spring damping give Cheng quicker
  weight shifts and a small overshoot. The raised wave spends 0.083 s on the way up and
  0.100 s on the way down in the forearm's horizontal range at 60 fps.
- The 1:1 hair comparison found 11 of 61,881 pixels beyond 2 px (0.018%, limit 0.5%).
  Adding both armpit patches changed zero pixels at rest. The light-edge counts on the
  dark backdrop went from 18 to 4 on the sleeve, 46 to 41 on the jacket lining, and 5 to 5
  on the trouser hem.
- Local overlays, 3× pose crops, 4× edge crops, and native stage strips are in
  `characters/cheng-xiaoshi/iki-char/qa/`, indexed in `verification.md`. Restart
  `VITE_CHARACTER=cheng-xiaoshi pnpm dev` and drive the gesture captures from the local
  WebSocket at `ws://127.0.0.1:8765/ws`. All 17 gestures stayed inside the 840×1280
  capture window with zero click-taking transitions in the scripted gesture and idle
  windows. Three repeat cues and a competing head tilt produced one clap. The idle clap
  reached the chest 18.92 s after connecting, and a separate body click played one clap.

## Lu Guang

The reference is the visible composite of `characters/lu-guang/source/Lu Guang.psd`.
The 576×1536 art is scaled about 1.90× to 1094×2918 and placed at (8, 46) on the
1100×4096 transparent canvas. The chin lands at about (550, 468). The previous
configuration is preserved in `characters/lu-guang/source/character.live2d.json`.

With `IKI_REPO` set to a built Iki checkout, run these commands from the Hikari root.

```sh
uv run --no-project --with psd-tools bash apps/desktop/dev/iki-pipeline/assemble-lu.sh
cp characters/lu-guang/iki-char/Lu.iki characters/lu-guang/model/Lu.iki
node apps/desktop/scripts/sync-packs.mjs
```

- `lu.landmarks.json` traces the spikes, parting and the tips of the front locks.
  Its `bodyOnly` regions include the dark shirt, trousers and collar outline. The
  PSD's speaking-mouth paint supplies the lips and interior.
- The pale-pixel cleanup starts below the hair. `refine-lu-layers.py` transfers
  the narrow locks to the layers in front of the ears, trims hidden back-hair
  fill, carries the neck shade behind the jaw and restores the sleeve seams.
  The pack caps ordinary arm lifts at 19°. The next degree exposed the patch edge.
- Click Lu Guang's body for Study Photo. He raises his painted hand to eye level,
  narrows his gaze and holds it, then lowers it. The visible reference leaves his
  hand empty. The other signatures are a slow nod with folded arms and a
  hand-to-chin pause. The 0.52× idle tempo, 0.23× idle amplitude and critically
  damped springs keep the weight shifts small and give him time to settle.
- The raised wave folds its elbow before the shoulder rises and straightens it
  after the shoulder lowers. Using the authored elbow curve keeps each pass
  through horizontal under 0.12 s at 30, 60 and 120 fps.
- The 1:1 comparison found 18 of 61,232 hair pixels beyond 2 px (0.029%, limit
  0.5%). Applying the two armpit patches changed zero rest-pose pixels. The
  light-edge counts on the dark backdrop went from 35 to 31 at the trouser thigh,
  4 to 4 at the knee, and 11 to 7 at the hem.
- Restart `VITE_CHARACTER=lu-guang pnpm dev` before capturing the stage. Drive
  the gestures from a local WebSocket core on `ws://127.0.0.1:8765/ws`. The
  same-scale overlays, dark-background crops and native captures are indexed
  at `characters/lu-guang/iki-char/qa/verification.md`.
- The 17 scripted gestures stayed within the 840×1280 stage at capture time, with
  zero click-taking transitions in their capture windows or the idle window.
  Three repeated study cues and a competing head tilt produced one held pose.
  Three repeated wave cues also produced one raise and return.
  The idle pose reached eye level about 20.24 s after connecting. A separate
  body-click capture also showed one raise, hold and return.

## Clap for Makima, Reze and Rize

Makima, Reze and Rize have a real palm-to-palm clap at chest height (`clap-reach` in
`src/avatar/iki/gestures.ts`). The build starts from each character's existing rig and adds
three clap parameters: `ParamClapReach` (both arms swing up to the chest), `ParamClapDepth`
(forearm foreshortening while the hands rise) and `ParamClapPalm` (flat palm-side hand twins).
The build scripts are in `apps/desktop/dev/iki-pipeline/`.

- `clap-hand.mjs` cuts Cheng Xiaoshi's painted flat hand
  (`characters/cheng-xiaoshi/source/clap-hand.png`), crops off Cheng's painted cuff, recolours
  the hand to the character's skin tone and places it in each forearm's texture crop at the
  wrist row.
- `pose-clap.mjs --flat` solves the two-bone arm chain so the centre of each flat palm meets
  at the chosen chest point, extends both elbows to ±170° and adds the `ParamClapDepth`
  warp. The sleeves stay on the original shoulder and elbow pivots. It removes old `_palm`
  twins and `armpit_clap_*` patches, so it must run **before** `palm-swap.mjs`.
- `palm-swap.mjs` adds the mirrored, wrist-bent palm twins (`ParamClapPalm`) with
  `--handL/--handR`, `--startL/--startR`, `--pad` and `--overlap=48`. It runs after
  `pose-clap.mjs` so the final model keeps both `_palm` twins and their `ParamClapPalm`
  bindings. `--overlap=48` carries the last forearm row behind the bent wrist to fill the
  seam wedge with the forearm's own paint (skin or cuff), so no gap or stray cuff piece
  shows. The gesture swaps the twins in early in the fast rise (up ≈ 0.4), where the hands
  are foreshortened and still apart.
- `clap-solve.mjs` re-aims the arms so the **forearms angle up** from the elbows to the hands. Seen
  from the front, a forearm that brings the hands to the chest points toward the viewer and looks
  shorter; at full painted length the only two-bone solution keeps the elbows high and the forearms
  level, and the bent hands sit on flat bars. `clap-solve.mjs` fixes the forearm's direction at
  contact (`--angle`, degrees above horizontal), works out how long the forearm must look for the
  upper arm to reach that elbow, and foreshortens it to that length on `ParamClapDepth`. It splits
  the forearm mesh at the wrist row, so only the forearm shortens and the hand moves along whole,
  and it replaces the `ParamClapReach` shoulder and elbow rotations to match.
- `clap-calibrate.mjs` runs `clap-solve.mjs` and asks iki's `probe_rig` where each `_palm` twin's
  palm centre lands at contact, then moves the aim by the miss until both palms are within 2 px. It
  prints the `--dx/--dy` corrections used below.
- `armpit-patch.mjs --gap` fills the shoulder gap the reach opens, behind the arm and in front
  of the body. Its warp collapses at `ParamClapReach: 0` and grows from the torso side to full
  size at `ParamClapReach: 1`, so the gap stays covered through the rise. It keeps the largest
  uncovered piece only, so a long thin gap gets its own narrow box (Reze's `armpit_clap_L2/L3`).

Final values (render scale 1× = 1100×4096 canvas). Every character uses `clap-solve.mjs
--angle=40 --contactY=820`:

| Character | palm-swap wristDeg / pad | startL / startR | sep | clap-solve corrections (from clap-calibrate.mjs) | armpit patches (box, yArm/yTorso, colour) |
|---|---|---|---:|---|---|
| Makima | 38° / 320 | 992 / 990 | -8 | `--dxL=-24.9 --dyL=27.4 --dxR=23.8 --dyR=28.1` | none needed: the shoulders turn under 2° |
| Reze | 38° / 360 | 938 / 947 | -8 | `--dxL=-21.1 --dyL=29.2 --dxR=30.2 --dyR=27.8` | R `220,600,240,520`, 800/805, auto skin · L `640,600,240,520`, 1050/1055 · L2 `715,700,60,330`, 1028/1030 · L3 `715,690,70,175`, 862/864 |
| Rize | 28° / 360 | 1025 / 1050 | 12 | `--dxL=-4.7 --dyL=17.4 --dxR=11.1 --dyR=17.3` | R `240,635,178,420`, 706/750, `161,158,168` · L `640,635,180,420`, 714/760, `169,165,174` |

The `wristDeg` is smaller than `90 - angle` because the flat hand drawing already leans about
12° out from its wrist axis; with these values the palms stand upright and press flat.

For each character, starting from its assembled rig (Reze and Rize:
`characters/<id>/iki-char/<Name>.iki`; Makima: `characters/makima/iki-char/full/makima.iki` from
`assemble-makima.sh`), in this order:

1. `pose-clap.mjs --flat` (adds `ParamClapReach`/`ParamClapDepth` and extends the elbows; removes
   old `_palm` twins and `armpit_clap_*` patches).
2. `clap-hand.mjs` for L and R.
3. `palm-swap.mjs <model> ParamClapPalm <wristDeg> --startL --startR --pad --handL --handR
   --overlap=48` (a quad forearm mesh is needed, so this runs before `clap-solve.mjs`).
4. `clap-calibrate.mjs <model> <solved> --angle=40 --contactY=820 --sep=<sep> --startL --startR`,
   which writes the solved model (or `clap-solve.mjs` with the corrections in the table).
5. `render_poses` rest and contact (`ParamClapReach`, `ParamClapDepth`, `ParamClapPalm` at 1) crops
   of each box, then `armpit-patch.mjs ... --param=ParamClapReach --near=0 --far=1
   --id=armpit_clap_<side> --gap` per patch.
6. Install it into `characters/<id>/model/<Name>.iki` and check the model still has both
   `forearm_L_palm`/`forearm_R_palm` parts and their `ParamClapPalm` bindings.

In the app, `resolveGesture` returns `clap-reach` for rigs that declare those three clap
parameters, so Character Studio shows the Clap chip for all three. `gestures.ts` holds
`ParamClapReach`/`ParamClapDepth`/`ParamClapPalm` at 1 through the three beats (t = 0.35, 0.5,
0.65), so the forearms stay foreshortened and angled up; between beats it parts the palms with a small shoulder lift (`ParamArmL/R: 7`), which
keeps the hands upright and parallel instead of tilting or crossing them. On the way up the
shoulders spread (up to `20°`, held until the hands near the top) so the hands rise apart at the waist, and the
palm twins swap in early in the fast rise. `IkiAvatar.ts` fades the idle arm sway out while
`ParamClapReach` is above zero and resets residual arm spring entries when a timed gesture
starts. To avoid a snap when a timed clap interrupts a wave, it snapshots the displayed
arm/elbow offsets and blends them into the authored timed pose over the first 20% of the
gesture (`blendTimedArmPose`); contact and the rest of the gesture keep the authored pose.
This shared path is covered for `clap-reach`, Cheng's `clap-fold` and Lu's `clap-palm-down`.

All rebuild scripts remove unreferenced embedded textures after removing old generated parts
(`texture-cleanup.mjs`), so the steps can be rerun without accumulating unused textures.

Verification: the rest pose matches the previous rigs except for 50–126 isolated outline pixels
per character along the forearms (the split forearm mesh rasterises its edge slightly
differently); the clap parameters default to 0 and the armpit patches collapse to nothing. The
clap was rendered with iki's `render_poses` along the gesture's own timeline (rest, rising at
t = 0.11, 0.13 and 0.15, contact, open) for all three characters: the hands rise apart in front
of the body, the forearms angle up about 40° from the elbows at contact, the palms stand upright
and press flat, and the wrists meet without crossing. Comparing rest and contact renders on a
magenta backdrop found no hole the clap opens inside any figure (under 30 stray outline pixels
each). It was also played in Character Studio for each character. The tracked contact sheet is
[`assets/previews/clap-poses.jpg`](../assets/previews/clap-poses.jpg).

![Clap poses for Makima, Reze and Rize: rest, rise 0.5, rise 0.8, rise 0.9, contact, open](../assets/previews/clap-poses.jpg)

## Verification that caught real defects

- **Overlay at matched scale** (`overlay.mjs`): reference | model | 50 % blend, chin and face centre
  aligned. It showed the oversized head, the low arms and the off-reference hair at a glance.
- **Hair pixel metric** (`hair-iou.mjs`, `hair-tol.mjs`): hair-coloured masks of a 1:1 render vs the
  reference, IoU plus "mismatches with no counterpart within 2 px" and the largest mismatched blob,
  with a red/blue diff map. Final Makima hair: 0.13–0.16 % of hair pixels beyond 2 px, largest blob
  15 px. (The eye/mouth exclusion boxes in `hair-tol.mjs` are canvas coordinates for that build;
  update them for another character.)
- **Motion poses with crops** (`render_poses` with `poses` + `crop`): ±30° turns, ±15–20° tilts,
  combined turn+nod+tilt, hair sway, every arm gesture's peak. Zoom 3–4× on the shoulders, lock
  tips and braid.
- **Bisect a stray fragment** with `render_poses`' `hideParts`: hide one part at a time until it goes.

## For AI agents driving Iki

- Before generating anything, ask whether a finished picture exists; if so, cut it.
- Never judge from a downscaled sheet; view crops at 1:1 or larger.
- Treat geometry-check advice as a hint: verify the row or pixel it names before moving a part
  (the shoulder-row check was wrong for long necks).
- Every `bodyOnly`/`shellLower` edit trades rest accuracy against motion: re-run both the pixel metric
  and the motion poses after each one. Hidden-at-rest regions (under a shoulder, behind a lock tip)
  are made-up fill; taper or remove them rather than leaving hard edges.
- A long braid passing behind a shoulder is hidden there in the picture: keep it whole in the back
  hair behind a body whose outline matches the picture there.
- Keep palette quantization off for the shipped model unless size matters more than edges.
- Record the transform (scale, anchor) and the landmarks: a later re-cut at another scale reuses them.

## How to ask for it (prompts that work)

Give the reference and a measurable bar, and keep the agent from stopping early:

```text
/goal Makima's hair matches the reference picture: at rest, under 0.5 % of hair pixels differ
by more than 2 px, and turns ±30°, tilts ±20° and the combined pose show no seams, holes or stray
fragments in 3× crops.
```

```text
Use characters/makima/source/Makima.psd as the reference. Cut every part from it with iki's
illustration cutter; generate only what the picture cannot show. Show me reference | model | overlay
at the same scale, at full size, after every change, and the motion poses zoomed on shoulders and hair.
```

Useful habits: one region at a time ("now only the hair", "now only the arms"); name the defect and
where ("the braid end pokes above her right shoulder at a 15° tilt"); ask for numbers, not adjectives;
say what is already right so it is not touched ("the head is perfect, don't change it").
