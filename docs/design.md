# Look and feel

Northworld's look is called **Cradle**: a diagnostic instrument in a corporate research facility. Every service wears it in two zones:

- **Chrome** is the shell around a service: the top bar, the page ground and the footer, and most of the home page. It is black glass with luminous ice-white hairlines, a measuring scale under the top bar, and wide-tracked capitals. It frames a service but never holds its data.
- **Detail** is the working surface inside: tables, panels, forms and code. It is graphite plates on a faint 16px grid, with monospace data and teal as the ink for whatever is live, selected or actionable.

Corners are square and lines are 1px. Light is a hairline, never a glow. Colour marks state and is never decoration: green, amber and red, desaturated. Motion is short and stops; only live indicators repeat, and all of it turns off under *reduce motion*.

## Tokens

The whole design is one file of design tokens, `theme/northworld-tokens.css`, in three layers:

| Layer | Examples | Use |
|---|---|---|
| primitives | `--nw-gray-900`…`100`, `--nw-teal-*`, `--nw-ice-*` | raw values; rarely used directly |
| roles | `--nw-surface`, `--nw-line`, `--nw-fg-2`, `--nw-accent`, `--nw-ok`, `--nw-chrome-ink`, `--nw-font-mono`, `--nw-label-*`, `--nw-dur` | what a service's theme maps its own variables onto |
| patterns | `--nw-grid`, `--nw-scale`, `--nw-lit-edge`, `--nw-sky` | backgrounds built from the roles |

## Adapters

Each service has an adapter that maps its own variables onto the roles:

- **Home page** (`home/index.html`): reads the tokens directly.
- **Forgejo** (`theme/forgejo-theme.css`): Forgejo's own dark theme with its `--steel-*`, `--color-*` and `--fonts-*` variables mapped onto the tokens. Code, diffs and every widget keep working, and it uses no template overrides, so a Forgejo upgrade can at worst change a detail of the look.
- **The Rookery** (`rookery/agenthost/ui/style.css`): its own rules on the tokens. It serves `/ui/style.css` as one file: the tokens file, without its header comment, in place of a marker comment near the top of its own (no `@import`). It serves the fonts and favicon from `theme/` too, so there is nothing to copy when the tokens change.
- **MLflow** (`theme/mlflow-theme.css`): MLflow has no themes, so the `mlflow` image adds `theme/mlflow-head.html` to the end of its page's `<head>`. That turns on MLflow's own dark mode and links the theme, which the front door serves from `/northworld/` on MLflow's name. The theme is a light touch on top of dark mode: Plex type, the side bar and the ground as black glass, the page on the grid, square controls, teal primary buttons, links and selection, and the runs table on the tokens. It uses only names MLflow gives (elements, its `du-bois-dark-*` and `ag-*` classes, ARIA roles), never its generated `css-*` classes, so an MLflow upgrade can at worst lose a detail of the look. Cradle is dark-only, so MLflow's light/dark switch lasts until the page reloads.
- **Multica** (`theme/multica/`): a [Multica theme](https://github.com/multica-ai/multica/blob/main/docs/theming.md) on Multica's public variables and anchors: the rail, the navigation panel and the bottom bar are the chrome, the page is detail on the grid, and labels are outlined in muted colours. A theme may load nothing from outside its folder, so it carries a copy of the tokens it uses (`./test.sh` checks the values still match) and links to the fonts. Multica keeps themes per browser, not per server, so install it once: `just multica-theme`, then in Multica **Settings → Appearance → Import theme**, pick `northworld-multica-theme.zip` and then **Northworld**. To update it, do the same again; the same theme id replaces the old one. Light and dark mode both get the Cradle palette.

Both services lead back home: their top bars start **Northworld / Forgejo** and **Northworld / AgentHost**, and *Northworld* opens the home page. Forgejo's link is `theme/forgejo-extra-links.tmpl`, installed as Forgejo's `extra_links` template (an extension point, so Forgejo's own templates stay as shipped). It drops `git.` from Forgejo's address to find the home page. The Rookery is given the address in `AGENTHOST_HOME_URL`.

The fonts are served from next to the tokens (and packed into the Multica theme), so the look loads nothing from outside the closed network. Forgejo's default theme is **northworld**, and its other themes stay in **Settings → Appearance**. An account keeps the theme it picked: to switch, choose **northworld** there. Browsers cache a theme for a few hours, so after a change a hard refresh shows it at once.
