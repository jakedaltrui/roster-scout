import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";

test("a decoded division sheet supplies search results without per-team images", async () => {
  function element(tag) {
    return {
      tag, children: [], style: {}, dataset: {},
      setAttribute() {}, addEventListener() {},
      appendChild(child) { this.children.push(child); },
      replaceChildren(child) { this.children = [child]; },
    };
  }

  const loads = [];
  const window = {};
  const results = { querySelectorAll: () => [visibleLogo] };
  class Image {
    set src(url) { loads.push(url); }
    decode() { return new Promise((resolve) => { this.finish = resolve; }); }
    constructor() { preloadedImage = this; }
  }
  let preloadedImage;
  runInNewContext(
    readFileSync(new URL("../../static/picker_logos.js", import.meta.url), "utf8"),
    { window, document: { createElement: element }, Image },
  );
  const picker = window.createPickerLogos(results);
  const sheet = { url: "/division.webp", columns: 16 };
  picker.preload(sheet);
  const visibleLogo = picker.create({ logo_slot: 17, logo_preview: "data:logo", team_id: "1" }, "logo", "A");
  assert.equal(visibleLogo.children[1].src, "data:logo");

  preloadedImage.finish();
  await Promise.resolve();
  assert.equal(visibleLogo.children[0].style.backgroundPosition, "-30px -30px");

  const searchLogo = picker.create({ logo_slot: 63, team_id: "45" }, "logo", "B");
  assert.equal(searchLogo.children.length, 1);
  assert.equal(searchLogo.children[0].style.backgroundImage, 'url("/division.webp")');
  assert.equal(searchLogo.children[0].style.backgroundPosition, "-450px -90px");
  picker.preload(sheet);
  assert.deepEqual(loads, ["/division.webp"]);
});
