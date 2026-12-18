// 前端构建脚本：esbuild + @vue/compiler-sfc（不依赖 rollup 原生模块）
import { build } from "esbuild";
import { compileScript, compileStyle, compileTemplate, parse } from "@vue/compiler-sfc";
import fs from "node:fs";
import path from "node:path";

const vuePlugin = {
  name: "vue-sfc",
  setup(b) {
    b.onLoad({ filter: /\.vue$/ }, async (args) => {
      const filename = args.path;
      const source = fs.readFileSync(filename, "utf-8");
      const id = Buffer.from(filename).toString("hex").slice(0, 8);
      const { descriptor, errors } = parse(source, { filename });
      if (errors.length) throw errors[0];
      const hasScript = !!descriptor.script || !!descriptor.scriptSetup;
      const script = hasScript ? compileScript(descriptor, { id }) : { content: "const __sfc_main__ = {};", bindings: {} };
      let code = script.content.replace(/export default\s*/, "const __sfc_main__ = ");
      if (descriptor.template) {
        const tpl = compileTemplate({
          source: descriptor.template.content,
          filename,
          id,
          compilerOptions: { bindingMetadata: script.bindings },
        });
        if (tpl.errors.length) throw tpl.errors[0];
        const t = tpl.code
          .replace(/export function render/, "function __render__")
          .replace(/export const render/, "const __render__");
        code += "\n" + t + "\n__sfc_main__.render = __render__;\n";
      }
      for (const style of descriptor.styles) {
        const res = compileStyle({ source: style.content, filename, id, scoped: style.scoped });
        if (res.errors.length) throw res.errors[0];
        code += `\n;(() => { const s = document.createElement('style'); s.textContent = ${JSON.stringify(res.code)}; document.head.appendChild(s); })();\n`;
      }
      code += "\nexport default __sfc_main__;\n";
      return { contents: code, loader: "ts", resolveDir: path.dirname(filename) };
    });
  },
};

fs.rmSync("dist", { recursive: true, force: true });
fs.mkdirSync("dist/assets", { recursive: true });

await build({
  entryPoints: ["src/main.ts"],
  bundle: true,
  outfile: "dist/assets/app.js",
  format: "esm",
  target: "es2020",
  minify: true,
  plugins: [vuePlugin],
  define: { "process.env.NODE_ENV": '"production"', __VUE_OPTIONS_API__: "true", __VUE_PROD_DEVTOOLS__: "false" },
  loader: { ".css": "css" },
  logLevel: "info",
});

const hasCss = fs.existsSync("dist/assets/app.css");
fs.writeFileSync(
  "dist/index.html",
  `<!doctype html>
<html lang="zh-CN">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>YUAN作</title>
    ${hasCss ? '<link rel="stylesheet" href="./assets/app.css" />' : ""}
  </head>
  <body>
    <div id="app"></div>
    <script type="module" src="./assets/app.js"></script>
  </body>
</html>
`,
);
console.log("built dist/index.html" + (hasCss ? " (+ app.css)" : ""));
