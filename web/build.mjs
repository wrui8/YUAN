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
      const hasScoped = descriptor.styles.some((s) => s.scoped);
      const script = hasScript ? compileScript(descriptor, { id }) : { content: "const __sfc_main__ = {};", bindings: {} };
      let code = script.content.replace(/export default\s*/, "const __sfc_main__ = ");
      if (hasScoped) code += `\n__sfc_main__.__scopeId = "data-v-${id}";\n`;
      if (descriptor.template) {
        const tpl = compileTemplate({
          source: descriptor.template.content,
          filename,
          id,
          scoped: hasScoped,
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
const favicon =
  "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E%3Cdefs%3E%3ClinearGradient id='g' x1='0' y1='0' x2='1' y2='1'%3E%3Cstop offset='0' stop-color='%235b8cff'/%3E%3Cstop offset='1' stop-color='%23a78bfa'/%3E%3C/linearGradient%3E%3C/defs%3E%3Crect width='64' height='64' rx='16' fill='url(%23g)'/%3E%3Ctext x='32' y='46' font-size='38' font-weight='700' text-anchor='middle' fill='white'%3E%E5%85%83%3C/text%3E%3C/svg%3E";
fs.writeFileSync(
  "dist/index.html",
  `<!doctype html>
<html lang="zh-CN">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <meta name="theme-color" content="#060810" />
    <link rel="icon" type="image/svg+xml" href="${favicon}" />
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
