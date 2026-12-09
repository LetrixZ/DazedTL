import icon from "../assets/brand/window-icon.png?inline";

// Several Remote UI tabs can be open on one window's games, each on its own
// project. This marks the tab whose project waits on the user, so it is found
// among the others: a dot before the title and one on the tab's icon, which is
// the window's icon (resources/icon.png) drawn small.
const LINK = "dazedtl-icon";
// Browsers draw the tab icon at 16 or 32 pixels; a larger drawing stays sharp.
const SIZE = 64;

let shown: string | undefined;
let wanted = false;
let alertIcon: Promise<string> | undefined;

function link() {
  let element = document.getElementById(LINK) as HTMLLinkElement | null;
  if (!element) {
    element = document.createElement("link");
    element.id = LINK;
    element.rel = "icon";
    element.type = "image/png";
    document.head.append(element);
  }
  return element;
}

function showIcon(url: string) {
  if (shown === url) return;
  shown = url;
  link().href = url;
}

/** The cat icon with an amber dot in its corner, apart from the teal by a ring. */
function drawAlertIcon(source: HTMLImageElement): string {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = SIZE;
  const context = canvas.getContext("2d");
  if (!context) return icon;
  context.drawImage(source, 0, 0, SIZE, SIZE);
  for (const [radius, color] of [
    [16, "#ffffff"],
    [12, "#f0a63c"],
  ] as const) {
    context.beginPath();
    context.arc(SIZE - 17, 17, radius, 0, Math.PI * 2);
    context.fillStyle = color;
    context.fill();
  }
  return canvas.toDataURL("image/png");
}

function alertMark(): Promise<string> {
  alertIcon ??= (async () => {
    const source = new Image();
    source.src = icon;
    await source.decode();
    return drawAlertIcon(source);
  })();
  return alertIcon;
}

/**
 * Names the tab after the open project and marks it while that project waits
 * on the user. The title keeps the mark where a tab shows no icon, or too
 * small to read, and names the same thing the icon does. index.html names the
 * same drawing for the page before this runs, and this inlines it because a
 * canvas may not read an image from the window's file:// page.
 */
export function applyTabMark(name: string, waiting: boolean) {
  const title = name ? `${name} — DazedTL` : "DazedTL";
  const marked = waiting ? `● ${title}` : title;
  if (document.title !== marked) document.title = marked;
  wanted = waiting;
  if (!waiting) return showIcon(icon);
  alertMark().then(
    (url) => {
      // The project may stop waiting while the icon is drawn.
      if (wanted) showIcon(url);
    },
    // A browser that cannot draw it keeps the plain icon and the title's mark.
    () => {
      if (wanted) showIcon(icon);
    },
  );
}
