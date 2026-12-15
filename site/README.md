# Focus Day landing page

The public page for new users (#181): what Focus Day does, the TUI demo,
install commands for each OS, getting-started steps and what's new.

Live at <https://tyler-arciniaga.github.io/OSPSD-Team-4/>.

## Where it is hosted, and why

**GitHub Pages**, as a static page built from this folder, instead of
replacing the product service's `GET /` page. Reasons:

- **No cold start.** The product service runs on Render's free plan and
  sleeps after about 15 minutes idle, so a first visit can wait up to a
  minute. A landing page that a classmate opens from a link must load at
  once.
- **The service's public pages stay locked down.** `GET /` and `GET /privacy`
  ([public_pages.py](../product/src/ospsd_team4_product/public_pages.py))
  send `Content-Security-Policy: default-src 'none'`: no styles, images or
  scripts. A landing page needs a stylesheet and the demo GIF. Loosening the
  production service's policy for a marketing page would widen what an
  injection on those pages could do, for no product benefit.
- **Google's consent screen is unaffected.** It points at the service's
  `GET /` (with the `google-site-verification` tag) and `/privacy`. Both stay
  as they are; `GET /` now links here, and this page links to the privacy
  policy.
- **Page edits do not redeploy the service.** Changing copy is a docs change,
  not a product release.

The page is plain HTML and CSS: no JavaScript, framework or build tooling.

## Files

| File | What it is |
| --- | --- |
| `index.html` | The page |
| `style.css` | Its styles, light and dark (`prefers-color-scheme`) |
| `build.sh` | Copies the page and the demo GIF (`product/docs/img/focus-day-demo.gif`, kept in one place) into an output folder |
| `test_site.py` | Checks, standard library only (below) |

## Preview locally

From the repository root:

```sh
sh site/build.sh _site
python3 -m http.server -d _site 8000
```

Then open <http://localhost:8000>. `_site/` is ignored by git.

## Checks

```sh
python3 -m unittest discover -s site -v
```

They fail when the page drifts from the repository:

- every command in a code block must appear in
  [INSTALL.md](../product/docs/INSTALL.md) or
  [GETTING_STARTED.md](../product/docs/GETTING_STARTED.md);
- **What's new** must name the newest release in
  [CHANGELOG.md](../product/tui/CHANGELOG.md). After a release, update that
  section;
- every link to a repository file, every `#` link and every file the page
  loads must exist;
- every image has alt text and a size; the page has `lang`, a viewport,
  landmarks and one `h1`; the privacy policy and bug report links are there.

Text and link colors meet WCAG AA contrast (4.5:1) in both color schemes;
the lowest pair is 5.7:1.

## Deploy

[`.github/workflows/pages.yml`](../.github/workflows/pages.yml) runs the
checks on pull requests that touch the page or the files it quotes, and on
`main` builds and deploys to Pages.

**One-time setup (repository admin):** Settings > Pages > Build and
deployment > Source: **GitHub Actions**. Until then the deploy job fails.
