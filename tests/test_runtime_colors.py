"""Exercise production render functions and CSS in an installed headless browser."""

import html
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest


class RuntimeColorTests(unittest.TestCase):
    def test_actual_browser_rendering(self):
        candidates = [shutil.which("google-chrome"), shutil.which("chromium"),
                      r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                      r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"]
        browser = next((p for p in candidates if p and Path(p).is_file()), None)
        if browser is None:
            self.skipTest("An installed Chrome/Chromium/Edge is required for runtime rendering tests")
        templates = Path(__file__).resolve().parents[1] / "healthmap_module_compiler/src/module_compiler/stage3/templates"
        source = (templates / "runtime_core.js").read_text(encoding="utf-8")
        # Isolate the unmodified production functions from application startup.
        functions = source[source.index("function applyRgbColor("):source.index("async function renderPanel(")]
        assertions = r"""
const results = [];
function check(label, actual, expected) {
  results.push({label, actual, expected});
}
async function renderCase(label, modifiers, expected) {
  const host = await renderContentBlock({textArray: [
    {type: "paragraph", text: "paragraph", modifiers},
    {type: "paragraph", text: `[STYLE=${modifiers.join(",")}]inline[/STYLE]`, modifiers: []},
    {type: "bullets", items: [{text: "bullet", modifiers}]}
  ]});
  document.body.appendChild(host);
  const nodes = [host.querySelector("p"), host.querySelector("span"), host.querySelector("li")];
  for (let i = 0; i < nodes.length; i++) {
    check(`${label}/${i}/computed`, getComputedStyle(nodes[i]).color, expected);
    check(`${label}/${i}/background`, nodes[i].style.backgroundColor, "");
  }
  return nodes;
}
(async () => {
  await renderCase("exact", ["color:#12abef"], "rgb(18, 171, 239)");
  await renderCase("uppercase", ["color:#ABCDEF"], "rgb(171, 205, 239)");
  await renderCase("black", ["color:#000000"], "rgb(0, 0, 0)");
  await renderCase("white", ["color:#ffffff"], "rgb(255, 255, 255)");
  await renderCase("leading-zero", ["color:#0012ab"], "rgb(0, 18, 171)");
  await renderCase("multiple-hex", ["color:#abcdef", "color:#123456"], "rgb(18, 52, 86)");
  for (const [name, expected] of [["blue", "rgb(70, 128, 193)"],
                                ["red", "rgb(198, 40, 40)"],
                                ["green", "rgb(99, 140, 53)"]]) {
    await renderCase(name, [name], expected);
    const nodes = await renderCase(name + "-over-hex", ["color:#12abef", name], expected);
    for (const node of nodes) check(name + "/no-inline-override", node.style.color, "");
  }
  await renderCase("named-cascade", ["green", "blue", "red", "color:#ffffff"], "rgb(99, 140, 53)");
  const combined = await renderCase("combined", ["bold", "italic", "center", "color:#12abef"], "rgb(18, 171, 239)");
  for (const node of combined) {
    check("bold", getComputedStyle(node).fontWeight, "700");
    check("italic", getComputedStyle(node).fontStyle, "italic");
  }
  check("paragraph-center", getComputedStyle(combined[0]).textAlign, "center");
  check("bullet-center", getComputedStyle(combined[2]).textAlign, "center");
  const mixed = await renderContentBlock({textArray: [{type: "paragraph", modifiers: [],
    text: "[STYLE=color:#123456]one[/STYLE][STYLE=color:#abcdef]two[/STYLE] default <img src=x>"}]});
  document.body.appendChild(mixed);
  check("mixed-first", getComputedStyle(mixed.querySelectorAll("span")[0]).color, "rgb(18, 52, 86)");
  check("mixed-second", getComputedStyle(mixed.querySelectorAll("span")[1]).color, "rgb(171, 205, 239)");
  check("default-control", mixed.querySelector("p").style.color, "");
  check("no-html-injection", mixed.querySelectorAll("img").length, 0);
  check("visible-text", mixed.querySelector("p").textContent, "onetwo default <img src=x>");
  const invalid = ["color:#abc", "color:#12345678", "color:#gggggg", "color:#123456\n",
    " color:#123456", "color:#123456;background:red", "color:rgb(1,2,3)",
    "color:var(--color)", "color:url(x)", "color:#123456\u0000", null, 12, {}, true];
  for (const value of invalid) {
    for (const tag of ["p", "span", "li"]) {
      const node = document.createElement(tag);
      applyRgbColor(node, [value]);
      check("strict-validation/" + JSON.stringify(value) + "/" + tag, node.getAttribute("style"), null);
    }
  }
  for (const value of invalid.filter(v => typeof v === "string" && !/\s|\u0000/.test(v))) {
    const nodes = await renderCase("invalid-render/" + value, [value], "rgb(34, 34, 34)");
    for (const node of nodes) check("invalid-render/no-inline", node.style.color, "");
  }
  document.getElementById("results").textContent = JSON.stringify({results});
})().catch(error => {
  document.getElementById("results").textContent = JSON.stringify({error: String(error.stack || error)});
});
"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            page = root / "runtime-colors.html"
            page.write_text(
                '<!doctype html><html><head><meta charset="utf-8">'
                f'<link rel="stylesheet" href="{(templates / "styles.css").as_uri()}">'
                '</head><body><pre id="results">pending</pre><script>'
                'const RuntimeState = {slides: [{header: "Test"}], currentIndex: 0};\n'
                + functions + "\n" + assertions + '</script></body></html>', encoding="utf-8")
            process = subprocess.run(
                [browser, "--headless=new", "--disable-gpu", "--no-first-run",
                 "--no-default-browser-check", "--allow-file-access-from-files",
                 f"--user-data-dir={root / 'profile'}", "--dump-dom", "--virtual-time-budget=5000",
                 page.as_uri()], capture_output=True, text=True, encoding="utf-8", timeout=45)
            self.assertEqual(process.returncode, 0, process.stderr[-2000:])
            match = re.search(r'<pre id="results">(.*?)</pre>', process.stdout, re.S)
            self.assertIsNotNone(match, process.stdout[-2000:] + process.stderr[-2000:])
            data = json.loads(html.unescape(match.group(1)))
            self.assertNotIn("error", data, data)
            self.assertGreater(len(data["results"]), 100)
            for result in data["results"]:
                with self.subTest(label=result["label"]):
                    self.assertEqual(result["actual"], result["expected"])


if __name__ == "__main__":
    unittest.main()
