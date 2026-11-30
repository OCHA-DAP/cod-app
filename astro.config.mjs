import { unified } from "@astrojs/markdown-remark";
import starlight from "@astrojs/starlight";
import svelte from "@astrojs/svelte";
import rehypeAstroRelativeMarkdownLinks from "astro-rehype-relative-markdown-links";
import { defineConfig } from "astro/config";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import sirv from "sirv";

// In dev, serve the local catalog/ at /catalog when it has been built; DATA_BASE reads it.
/** @returns {import("vite").Plugin} */
function localCatalog() {
  const local = existsSync("catalog/catalog.json");
  return {
    name: "local-catalog",
    apply: "serve",
    config: () => ({ define: { "import.meta.env.LOCAL_CATALOG": JSON.stringify(local) } }),
    configureServer(server) {
      console.log(`data: ${local ? "local catalog/" : "source.coop"}`);
      if (!local) return;
      const serve = sirv("catalog", { dev: true });
      // Hidden files stay unserved, as the push leaves them out.
      server.middlewares.use("/catalog", (req, res, next) => {
        if (!/\/\./.test(req.url ?? "")) return serve(req, res, next);
        res.statusCode = 404;
        res.end();
      });
      // Each location's gov tiles from its own build, which the explorer reads for one location.
      const devTiles = sirv("tmp/catalog/cache/gov_tiles", { dev: true });
      server.middlewares.use("/dev-tiles", (req, res, next) =>
        devTiles(req, res, () => {
          res.statusCode = 404;
          res.end();
        }),
      );
    },
  };
}

const PICKS = fileURLToPath(new URL("./src/lib/explorer/decisions.csv", import.meta.url));

// Quotes like Python's csv.writer, so the sheet pull and a dev save write the same bytes.
/** @param {string} v */
const csvCell = (v) => (/[",\r\n]/.test(v) ? `"${v.replace(/"/g, '""')}"` : v);

// In dev, the explorer's pick editor saves rows to decisions.csv through POST /__picks.
/** @returns {import("vite").Plugin} */
function localPicks() {
  let written = "";
  return {
    name: "local-picks",
    apply: "serve",
    config: () => ({ define: { "import.meta.env.PICKS_WRITABLE": "true" } }),
    configureServer(server) {
      server.middlewares.use("/__picks", async (req, res) => {
        /** @param {number} code @param {string} msg */
        const fail = (code, msg) => {
          res.statusCode = code;
          res.end(msg);
        };
        if (req.method !== "POST") return fail(405, "POST only");
        // A JSON body needs a CORS preflight, so other sites can't post picks from the browser.
        if (!req.headers["content-type"]?.startsWith("application/json") || (req.headers.origin && req.headers.origin !== `http://${req.headers.host}`)) {
          return fail(403, "Same-origin JSON only");
        }
        let body = "";
        for await (const chunk of req) body += chunk;
        let row;
        try {
          row = JSON.parse(body);
        } catch {
          return fail(400, "Bad JSON");
        }
        const { iso3, selected_source: source, accepted, rationale } = row ?? {};
        const { ADMIN_SOURCES } = await server.ssrLoadModule("/src/lib/explorer/sources.ts");
        const known = new Set(["none", ...ADMIN_SOURCES.map((/** @type {{ id: string }} */ s) => s.id)]);
        if (!/^[A-Z]{3}$/.test(iso3 ?? "") || !known.has(source) || typeof accepted !== "boolean" || typeof rationale !== "string") {
          return fail(400, "Bad row");
        }
        try {
          const lines = readFileSync(PICKS, "utf8").split("\n");
          const i = lines.findIndex((l) => l.startsWith(`${iso3},`));
          if (i < 1) return fail(404, `${iso3} isn't in decisions.csv`);
          const text = rationale.replace(/\s*[\r\n]+\s*/g, " ").trim();
          lines[i] = [iso3, source, String(accepted), csvCell(text)].join(",");
          written = lines.join("\n");
          writeFileSync(PICKS, written);
          res.end("ok");
        } catch (e) {
          fail(500, String(e));
        }
      });
    },
    // The page already shows a saved edit, so the file change only invalidates the module.
    hotUpdate({ file, modules }) {
      if (file !== PICKS || readFileSync(file, "utf8") !== written) return;
      for (const m of modules) this.environment.moduleGraph.invalidateModule(m);
      return [];
    },
  };
}

export default defineConfig({
  site: "https://cod.unocha.org",
  scopedStyleStrategy: "where",
  integrations: [
    starlight({
      title: "Tools",
      disable404Route: true,
      favicon: "/icons/favicon.svg",
      customCss: ["./src/styles/brand.css", "./src/styles/site-tokens.css", "./src/styles/starlight-ocha.css"],
      components: {
        Head: "./src/lib/components/starlight/Head.astro",
        Header: "./src/lib/components/starlight/Header.astro",
        Sidebar: "./src/lib/components/starlight/Sidebar.astro",
        ThemeProvider: "./src/lib/components/starlight/ThemeProvider.astro",
        ThemeSelect: "./src/lib/components/starlight/ThemeSelect.astro",
      },
      sidebar: [
        { label: "Overview", link: "/tools/docs/" },
        { label: "Agents", items: [{ autogenerate: { directory: "tools/docs/agents" } }] },
        { label: "1. Schema", items: [{ autogenerate: { directory: "tools/docs/1-schema" } }] },
        { label: "2. Topology", items: [{ autogenerate: { directory: "tools/docs/2-topology" } }] },
        { label: "3. Edge matching", items: [{ autogenerate: { directory: "tools/docs/3-edge" } }] },
        { label: "4. Codes", items: [{ autogenerate: { directory: "tools/docs/4-codes" } }] },
        { label: "5. Names", items: [{ autogenerate: { directory: "tools/docs/5-names" } }] },
        { label: "6. Packaging", items: [{ autogenerate: { directory: "tools/docs/6-packaging" } }] },
      ],
    }),
    svelte(),
  ],
  markdown: {
    processor: unified({
      rehypePlugins: [
        [
          rehypeAstroRelativeMarkdownLinks,
          { collectionBase: false, trailingSlash: "always" },
        ],
      ],
    }),
  },
  vite: {
    plugins: [localCatalog(), localPicks()],
    resolve: {
      // Resolve MDX imports in the symlinked py docs from this project's node_modules.
      preserveSymlinks: true,
      alias: {
        $lib: fileURLToPath(new URL("./src/lib", import.meta.url)),
      },
    },
    optimizeDeps: {
      exclude: ["@duckdb/duckdb-wasm"],
    },
  },
});
