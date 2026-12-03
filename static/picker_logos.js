(() => {
  "use strict";

  window.createPickerLogos = (results) => {
    const size = 30;
    let current;

    function renderSprite(target, slot) {
      const { url, columns } = current.sheet;
      const sprite = document.createElement("span");
      sprite.style.display = "block";
      sprite.style.width = sprite.style.height = `${size}px`;
      sprite.style.backgroundImage = `url("${url}")`;
      sprite.style.backgroundRepeat = "no-repeat";
      sprite.style.backgroundSize = `${columns * size}px auto`;
      sprite.style.backgroundPosition = `-${slot % columns * size}px -${Math.floor(slot / columns) * size}px`;
      target.replaceChildren(sprite);
    }

    function preload(sheet) {
      if (current?.sheet.url === sheet?.url) return;
      current = undefined;
      if (!sheet?.url || !Number.isInteger(sheet.columns) || sheet.columns < 1) return;
      const image = new Image();
      if (typeof image.decode !== "function") return;
      const pending = { sheet, image, ready: false };
      current = pending;
      image.src = sheet.url;
      image.decode().then(() => {
        if (current !== pending) return;
        pending.ready = true;
        for (const logo of results.querySelectorAll("[data-picker-logo-slot]")) {
          renderSprite(logo, Number(logo.dataset.pickerLogoSlot));
        }
      }, () => {
        if (current === pending) current = undefined;
      });
    }

    function create(team, className, initials, fallbackClass = "") {
      const logo = document.createElement("span");
      logo.className = className;
      logo.setAttribute("aria-hidden", "true");
      if (Number.isInteger(team.logo_slot)) {
        logo.dataset.pickerLogoSlot = team.logo_slot;
        if (current?.ready) {
          renderSprite(logo, team.logo_slot);
          return logo;
        }
      }

      const fallback = document.createElement("span");
      fallback.className = fallbackClass;
      fallback.textContent = initials;
      logo.appendChild(fallback);
      const teamId = String(team.team_id || "");
      const source = String(team.logo_url || "").trim()
        || (/^\d+$/.test(teamId) && `/api/team-logo/${teamId}`);
      if (source) {
        const image = document.createElement("img");
        image.alt = "";
        image.loading = team.logo_preview ? "eager" : "lazy";
        image.decoding = "async";
        image.width = image.height = size;
        image.referrerPolicy = "no-referrer";
        image.addEventListener("load", () => { fallback.hidden = true; });
        image.addEventListener("error", () => {
          if (team.logo_preview && image.getAttribute("src") === team.logo_preview) image.src = source;
          else image.remove();
        });
        image.src = team.logo_preview || source;
        logo.appendChild(image);
      }
      return logo;
    }

    return { preload, create };
  };
})();
