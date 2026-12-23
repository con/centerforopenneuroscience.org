/* SPDX-FileCopyrightText: 2026 Yaroslav Halchenko <yaroslav.o.halchenko@dartmouth.edu>
 * SPDX-License-Identifier: MIT
 *
 * Generated with Claude Code
 *
 * Another site's page, shown here on request:
 *
 *   <details data-embed-src="https://neuroschema.org/ecosystem/embed/?only=bids&amp;theme=light"
 *            data-embed-title="BIDS in the NeuroSchema ecosystem graph">
 *     <summary>NeuroSchema graph</summary>
 *     <p>... a link that works without JavaScript ...</p>
 *     <div class="embed-slot"></div>
 *   </details>
 *
 * The frame is made the first time the reader opens the <details>, so a
 * page with many of them asks the other site for nothing until then, and
 * that site learns of a visit only from a reader who asked to see it.  It
 * is kept once made: closing and reopening does not load it again.
 */
(function () {
  "use strict";

  function fill(fold) {
    var slot = fold.querySelector(".embed-slot");
    if (!slot || slot.firstChild) return;
    var frame = document.createElement("iframe");
    frame.src = fold.getAttribute("data-embed-src");
    frame.title = fold.getAttribute("data-embed-title") || "";
    frame.setAttribute("loading", "lazy");
    frame.setAttribute("referrerpolicy", "no-referrer");
    slot.appendChild(frame);
  }

  function auto() {
    document.querySelectorAll("details[data-embed-src]").forEach(function (fold) {
      fold.addEventListener("toggle", function () { if (fold.open) fill(fold); });
      if (fold.open) fill(fold);
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", auto);
  else auto();
})();
