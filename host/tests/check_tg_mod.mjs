// SPDX-License-Identifier: AGPL-3.0-or-later
// Exercise the actual TinkerGlass archive reader and install planner offline.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const [, , sdk, archive] = process.argv;
const fromSdk = file => import(pathToFileURL(resolve(sdk, "host/core/src", file)));
const { readModRelease } = await fromSdk("mod/release.ts");
const { resolveSelection } = await fromSdk("plan.ts");
const { meta } = await readModRelease(new Uint8Array(readFileSync(archive)));
const read = path => JSON.parse(readFileSync(resolve(sdk, path, "mod.json"), "utf8"));
const mods = ["device/core/menu", "device/core/display", "device/core/settings", "mods/analog",
              "mods/aircraft_list", "mods/background", "mods/sounds"].map(path => ({ manifest: read(path) }));
mods.push({ manifest: meta.manifest });
const bundle = { meta: { sdk: meta.sdk, mods } };
const raven = meta.manifest.id;
const select = (wanted, fw = "01.00.1600") => resolveSelection(bundle, wanted, fw);
assert.equal(meta.manifest.name, "Raven Analog");
assert.equal(meta.manifest.default, false);
assert.deepEqual(meta.manifest.platforms, { zv902: "1.0.1600" });
assert.ok(select([raven, "aircraft_list", "sounds", "background"]).mods.some(m => m.manifest.id === raven));
for (const wanted of [[raven, "analog"], ["analog", raven]])
  assert.ok(select(wanted).mods.some(m => m.manifest.id === raven));
assert.throws(() => select([raven], "01.00.0900"), /not compatible/);
assert.throws(() => select([raven], "01.00.1700"), /not compatible/);
console.log("TinkerGlass accepted Raven on G3 1600 with Aircraft List, Sounds and Background.");
console.log("TinkerGlass accepted Raven next to Analog FPV in both selection orders.");
console.log("Other firmware versions rejected.");
