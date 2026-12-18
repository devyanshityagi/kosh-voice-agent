/* Top navigation shared by every Kosh Bank page.
 *
 * Marks the section you are in and, on phones, opens the links from a Menu button.
 */
(() => {
  "use strict";
  const nav = document.getElementById("siteNav");
  const toggle = document.getElementById("navToggle");
  if (!nav || !toggle) return;

  const path = location.pathname.replace(/\/+$/, "") || "/";
  const section = path === "/" ? "home" : path.split("/")[1];
  for (const a of nav.querySelectorAll("[data-nav]")) {
    if (a.dataset.nav === section) a.setAttribute("aria-current", "page");
  }

  const isOpen = () => toggle.getAttribute("aria-expanded") === "true";
  function setOpen(open) {
    toggle.setAttribute("aria-expanded", String(open));
    nav.classList.toggle("open", open);
  }
  toggle.addEventListener("click", () => setOpen(!isOpen()));
  document.addEventListener("click", (ev) => {
    if (isOpen() && !nav.contains(ev.target)) setOpen(false);
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && isOpen()) {
      setOpen(false);
      toggle.focus();
    }
  });
  // Close the menu when the window grows past the phone layout.
  const wide = window.matchMedia("(min-width: 861px)");
  const onWide = () => { if (wide.matches) setOpen(false); };
  if (wide.addEventListener) wide.addEventListener("change", onWide);
})();
