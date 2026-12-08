import {copyFile, mkdir} from "node:fs/promises";
import {build} from "esbuild";

await mkdir("www", {recursive: true});
await Promise.all([
  ...["index.html", "phone.css", "manifest.webmanifest", "icon.png", "touch.png"].map((file) => copyFile("src/" + file, "www/" + file)),
  build({entryPoints: ["src/phone.js"], bundle: true, format: "esm", outfile: "www/phone.js", minify: true,
    legalComments: "eof", target: ["safari15", "chrome100"]}),
]);
