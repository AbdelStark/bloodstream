# The website

https://abdelstark.github.io/bloodstream/: a front page, the [message board](../examples/board/README.md) and the documents of this repository. The documents are built from the Markdown files, so there is no second copy to keep up to date.

The board on the site talks to no server. The engine of bloodstream runs in the browser as WebAssembly, on a simulated disk.

## Build

Blood 0.0.27, Clang and `wasm-ld`, and Node.js 22 or later. If the tools have a version in their names, set `BLOOD_CC=clang-18` and `BLOOD_WASM_LD=wasm-ld-18`.

```sh
blood build bloodstream.web --target wasm32-unknown-unknown --emit cdylib --release --wasm-stack-size 1048576 -o bloodstream.wasm
node site/build.mjs --serve         # http://localhost:4173/bloodstream/
```

The build needs no package from npm. It stops at a broken link between documents.

## Test

```sh
node --test --test-force-exit examples/board/test/board.test.mjs      # the board on the engine, with power cuts
blood build --release bloodstream.cli.main -o bloodstream
node --test --test-force-exit examples/board/test/server.test.mjs     # the board against a real server
npm --prefix site ci && (cd site && npx playwright install chromium)
node --test --test-force-exit site/tests/browser.test.mjs             # the built site in Chromium, with axe
```

`CHROMIUM=/path/to/chromium` uses a browser that you have.

## Publish

[site.yml](../.github/workflows/site.yml) runs all of this for every pull request, and publishes `site/dist` to GitHub Pages from `main`. In the settings of the repository, the source of Pages must be "GitHub Actions".
