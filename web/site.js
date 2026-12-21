// T: texts in the page's language (written by build.py).
// Downloads: if a version is published on GitHub, link each installer directly.
const go = document.getElementById("go");
if (go) {
  const kinds = [["_amd64.deb", "Linux (.deb)"], ["-setup.exe", "Windows (.exe)"], ["-arm64.dmg", `${T["macOS, chip M"]} (.dmg)`]];
  const os = /Win/.test(navigator.userAgent) ? 1 : /Mac/.test(navigator.userAgent) ? 2 : 0;
  fetch("https://api.github.com/repos/adavidarevalo/Vektor-odb/releases/latest").then(r => {
    if (r.status === 404) {
      document.getElementById("relnote").textContent = T["La primera versión pública aún no está publicada."];
      go.querySelector("a").lastChild.textContent = T["Ver Releases en GitHub"];
    }
    return r.ok ? r.json() : null;
  }).then(rel => {
    if (!rel) return;
    const links = kinds.map(([end, label], i) => ({ i, label, a: rel.assets.find(a => a.name.endsWith(end)) })).filter(x => x.a);
    if (!links.length) return;
    links.sort((x, y) => (y.i === os) - (x.i === os));
    document.getElementById("ver").textContent = rel.tag_name;
    document.getElementById("relnote").textContent = T["Windows, macOS con chip M y Linux"];
    go.replaceChildren(...links.map((x, n) => {
      const a = document.createElement("a");
      a.className = n ? "btn" : "btn main";
      a.href = x.a.browser_download_url;
      a.textContent = `${x.label} · ${Math.round(x.a.size / 1e6)} MB`;
      return a;
    }));
  }).catch(() => {});
}

// Documentation: copy commands, active section and search.
const toc = document.getElementById("toc");
if (toc) {
  const small = matchMedia("(max-width:940px)");
  const fit = () => { toc.open = !small.matches; };
  fit(); small.addEventListener("change", fit);

  for (const pre of document.querySelectorAll(".code pre")) {
    const b = document.createElement("button");
    b.type = "button"; b.textContent = T["Copiar"];
    b.onclick = () => navigator.clipboard.writeText(pre.textContent.trimEnd())
      .then(() => { b.textContent = T["Copiado"]; }, () => { b.textContent = T["No se pudo"]; })
      .finally(() => setTimeout(() => { b.textContent = T["Copiar"]; }, 1600));
    pre.after(b);
  }

  const links = [...toc.querySelectorAll("nav a")];
  const heads = links.map(a => document.getElementById(decodeURIComponent(a.hash.slice(1))));
  const fold = s => s.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
  const texts = heads.map(h => {
    let t = h.textContent;
    for (let n = h.nextElementSibling; n && !/^H[23]$/.test(n.tagName); n = n.nextElementSibling) t += " " + n.textContent;
    return fold(t);
  });
  document.getElementById("q").addEventListener("input", e => {
    const words = fold(e.target.value).split(/\s+/).filter(Boolean);
    let any = false;
    links.forEach((a, i) => { a.hidden = !words.every(w => texts[i].includes(w)); any ||= !a.hidden; });
    document.getElementById("none").hidden = any;
  });
  toc.querySelector("nav").addEventListener("click", () => { if (small.matches) toc.open = false; });

  const mark = () => {
    let on = 0;
    heads.forEach((h, i) => { if (h.getBoundingClientRect().top < 140) on = i; });
    links.forEach((a, i) => a.classList.toggle("on", i === on));
    if (!small.matches) {
      const a = links[on], top = a.offsetTop - toc.offsetTop;
      if (top < toc.scrollTop + 100 || top > toc.scrollTop + toc.clientHeight - 60) toc.scrollTop = top - toc.clientHeight / 2;
    }
  };
  addEventListener("scroll", mark, { passive: true });
  mark();
}
