/* Saldoboken — klientlogik.
 * Ett enda självhostat skript (CSP: inga inline-skript). Allt kopplas via
 * event-delegering på document, så det fungerar oavsett om sidan laddats
 * normalt eller bytts in av htmx (hx-boost).
 */
(function () {
  "use strict";

  // ---------------------------------------------------------------- helpers
  function $(sel, root) { return (root || document).querySelector(sel); }
  function $$(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }

  /** "1 250,50" / "1250.5" / "1250" -> öre (heltal). Ogiltigt -> NaN, tomt -> 0. */
  function tillOre(v) {
    var s = String(v || "").replace(/[\s ]/g, "").replace(",", ".");
    if (!s) return 0;
    if (!/^\d{1,11}(\.\d{1,2})?$/.test(s)) return NaN;
    var delar = s.split(".");
    return parseInt(delar[0], 10) * 100 + (delar[1] ? parseInt((delar[1] + "0").slice(0, 2), 10) : 0);
  }
  /** öre -> "1 250,50" */
  function kr(ore) {
    var neg = ore < 0; ore = Math.abs(ore);
    var hel = String(Math.floor(ore / 100)).replace(/\B(?=(\d{3})+(?!\d))/g, " ");
    return (neg ? "-" : "") + hel + "," + String(ore % 100).padStart(2, "0");
  }
  /** öre -> "1250,50" (för inmatningsfält: ingen tusentalsavgränsare) */
  function krFalt(ore) { return Math.floor(ore / 100) + "," + String(ore % 100).padStart(2, "0"); }
  function kontoNr(v) { var m = String(v || "").match(/^\s*(\d{4})/); return m ? parseInt(m[1], 10) : null; }
  /** Samma heltalsmatematik som services.expand_moms. */
  function delaBrutto(brutto, sats) { var netto = Math.floor(brutto * 100 / (100 + sats)); return { netto: netto, moms: brutto - netto }; }
  function momsKonto(konto, sats) {
    if (konto >= 3000 && konto <= 3999) return { 25: 2611, 12: 2621, 6: 2631 }[sats] || 2611;
    return 2641;
  }

  // ------------------------------------------------------ htmx-integration
  document.addEventListener("htmx:beforeSwap", function (e) {
    var st = e.detail.xhr.status;
    // Valideringsfel, saknad behörighet (403) och spärr (429) renderas som vanliga
    // sidor: visa dem. Tidigare laddades sidan om vid 403, så en läsbehörig som
    // försökte bokföra fick bara tillbaka ett tomt formulär utan förklaring.
    if (st >= 400 && st < 500) { e.detail.shouldSwap = true; e.detail.isError = false; }
    else if (st >= 500) {
      // serverfel: ladda om på riktigt så att användaren ser vad som hände
      e.detail.shouldSwap = false;
      window.location.reload();
    }
  });

  // ------------------------------------------------ verifikationsformulär
  var kontoNamn = null;
  function namnFor(nr) {
    if (!kontoNamn) {
      kontoNamn = {};
      $$("#kontolista option").forEach(function (o) { kontoNamn[o.value] = o.textContent; });
    }
    return kontoNamn[String(nr)];
  }

  function radIndexNasta() {
    var max = -1;
    $$("#rader tr.rad").forEach(function (tr) { max = Math.max(max, parseInt(tr.getAttribute("data-index"), 10) || 0); });
    return max + 1;
  }
  function laggTillRad(fokus) {
    var mall = $("#rad-mall"), body = $("#rader");
    if (!mall || !body) return null;
    var html = mall.innerHTML.replace(/__i__/g, String(radIndexNasta()));
    body.insertAdjacentHTML("beforeend", html);
    var tr = body.lastElementChild;
    if (fokus) $("input.konto", tr).focus();
    return tr;
  }

  function uppdateraRad(tr) {
    var konto = kontoNr($("input.konto", tr).value);
    var namnEl = $(".konto-namn", tr);
    var raw = $("input.konto", tr).value.trim();
    if (!raw) { namnEl.textContent = ""; namnEl.classList.remove("okand"); }
    else if (konto && namnFor(konto)) { namnEl.textContent = namnFor(konto); namnEl.classList.remove("okand"); }
    else { namnEl.textContent = "Okänt konto"; namnEl.classList.add("okand"); }

    var hint = $(".rad-hint", tr);
    var sats = $("select.moms", tr).value;
    var brutto = $("input.brutto", tr).checked;
    var belopp = tillOre($("input.debet", tr).value) || tillOre($("input.kredit", tr).value);
    if (brutto && sats !== "" && belopp > 0 && konto) {
      var d = delaBrutto(belopp, parseInt(sats, 10));
      hint.textContent = sats === "0" ? "ingen moms" : "netto " + kr(d.netto) + " + moms " + kr(d.moms) + " → " + momsKonto(konto, parseInt(sats, 10));
    } else if (brutto && sats === "") {
      hint.textContent = "välj momssats";
    } else {
      hint.textContent = "";
    }
    ["debet", "kredit"].forEach(function (c) {
      var inp = $("input." + c, tr);
      inp.classList.toggle("fel", isNaN(tillOre(inp.value)));
    });
  }

  function uppdateraBalans() {
    var form = $("#verform");
    if (!form) return;
    var d = 0, k = 0, fel = false, ifyllda = 0, saknarKonto = false;
    $$("#rader tr.rad").forEach(function (tr) {
      var dv = tillOre($("input.debet", tr).value), kv = tillOre($("input.kredit", tr).value);
      if (isNaN(dv) || isNaN(kv)) { fel = true; return; }
      if (dv || kv) { ifyllda++; if (!$("input.konto", tr).value.trim()) saknarKonto = true; }
      if (dv && kv) fel = true;
      d += dv; k += kv;
    });
    $("#sum_debet").textContent = kr(d);
    $("#sum_kredit").textContent = kr(k);
    var st = $("#balans_status"), knapp = $("#spara");
    var ok = false;
    if (fel) { st.className = "balans-status fel-s"; st.textContent = "Ogiltigt belopp eller både debet och kredit på en rad"; }
    else if (ifyllda === 0) { st.className = "balans-status tom-s"; st.textContent = "Fyll i rader"; }
    else if (saknarKonto) { st.className = "balans-status fel-s"; st.textContent = "Konto saknas på en rad"; }
    else if (d !== k) { st.className = "balans-status fel-s"; st.textContent = "Differens " + kr(Math.abs(d - k)) + " (saknas på " + (d > k ? "kredit" : "debet") + ")"; }
    else if (ifyllda < 2) { st.className = "balans-status fel-s"; st.textContent = "Minst två rader"; }
    else { st.className = "balans-status ok-s"; st.textContent = "Balanserar"; ok = true; }
    knapp.disabled = !ok;
    return { debet: d, kredit: k };
  }

  function initVerform(root) {
    var form = $("#verform", root);
    if (!form) return;
    $$("#rader tr.rad", root).forEach(uppdateraRad);
    uppdateraBalans();
    // se till att det alltid finns en tom rad att skriva i
    var rader = $$("#rader tr.rad", root);
    var sista = rader[rader.length - 1];
    if (sista && ($("input.konto", sista).value || $("input.debet", sista).value || $("input.kredit", sista).value)) laggTillRad(false);
    // fokus: beskrivning om tom, annars första tomma kontofält (bankrad-förifyllning)
    var besk = $("#beskrivning", root);
    if (besk && besk.value) {
      var tomKonto = $$("#rader input.konto", root).filter(function (i) { return !i.value; })[0];
      if (tomKonto) tomKonto.focus();
    }
  }

  // inmatning i rader
  document.addEventListener("input", function (e) {
    var t = e.target;
    var tr = t.closest && t.closest("#rader tr.rad");
    if (tr) {
      // debet XOR kredit: skriver man i ena tömmer man den andra
      if (t.classList.contains("debet") && t.value) $("input.kredit", tr).value = "";
      if (t.classList.contains("kredit") && t.value) $("input.debet", tr).value = "";
      uppdateraRad(tr);
      uppdateraBalans();
      // auto-rad: när sista raden får innehåll läggs en ny tom rad till (synkront: inga dubletter)
      var alla = $$("#rader tr.rad");
      if (alla[alla.length - 1] === tr && $("input.konto", tr).value && (tillOre($("input.debet", tr).value) || tillOre($("input.kredit", tr).value))) {
        laggTillRad(false);
      }
    }
    if (t.id && t.id.indexOf("m_") === 0) mallForhands();
    if (t.id === "beskrivning") hamtaForslag();
  });
  document.addEventListener("change", function (e) {
    if (e.target.hasAttribute && e.target.hasAttribute("data-autosubmit") && e.target.form) {
      e.target.form.requestSubmit ? e.target.form.requestSubmit() : e.target.form.submit();
      return;
    }
    var tr = e.target.closest && e.target.closest("#rader tr.rad");
    if (tr) { uppdateraRad(tr); uppdateraBalans(); }
    if (e.target.id && e.target.id.indexOf("m_") === 0) mallForhands();
  });

  document.addEventListener("click", function (e) {
    var t = e.target;
    if (t.closest && t.closest("button.ta-bort")) {
      var tr = t.closest("tr.rad");
      if ($$("#rader tr.rad").length > 1) tr.remove();
      else $$("input", tr).forEach(function (i) { if (i.type === "checkbox") i.checked = false; else i.value = ""; });
      uppdateraBalans();
      return;
    }
    if (t.id === "addrad") { laggTillRad(true); return; }
    if (t.id === "m_fyll") { mallFyll(); return; }
    var chip = t.closest && t.closest("button.chip[data-konto]");
    if (chip) { anvandForslag(chip); return; }
    var klickrad = t.closest && t.closest("tr.klickbar[data-href]");
    if (klickrad && !t.closest("a, button, form, input, select")) {
      var l = klickrad.querySelector("a[href]");
      if (l) l.click(); else window.location.href = klickrad.getAttribute("data-href");
    }
  });

  // tangentbord: kalkylbladskänsla i raderna
  document.addEventListener("keydown", function (e) {
    var t = e.target;
    var form = $("#verform");
    if (form && (e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      if (!$("#spara").disabled) form.requestSubmit ? form.requestSubmit() : form.submit();
      return;
    }
    var tr = t.closest && t.closest("#rader tr.rad");
    if (tr && e.key === "=" && t.classList.contains("belopp") && !t.value) {
      // "=" fyller differensen på den här sidan
      e.preventDefault();
      var s = uppdateraBalans();
      var diff = t.classList.contains("debet") ? s.kredit - s.debet : s.debet - s.kredit;
      if (diff > 0) { t.value = krFalt(diff); t.dispatchEvent(new Event("input", { bubbles: true })); }
      return;
    }
    if (tr && e.key === "Enter" && t.tagName === "INPUT" && t.type !== "checkbox") {
      e.preventDefault();
      var falt = $$("#rader input:not([type=checkbox]), #rader select");
      var i = falt.indexOf(t);
      // hoppa över kredit om debet fylldes (och tvärtom är nästa rad)
      var nasta = falt[i + 1];
      if (t.classList.contains("debet") && t.value) nasta = falt[i + 2]; // förbi kredit till moms
      if (t.classList.contains("kredit") || (t.classList.contains("debet") && t.value)) {
        // efter belopp: till nästa rads konto
        var alla = $$("#rader tr.rad");
        var idx = alla.indexOf(tr);
        var nastaRad = alla[idx + 1] || laggTillRad(false);
        nasta = $("input.konto", nastaRad);
      }
      if (nasta) { nasta.focus(); if (nasta.select) nasta.select(); }
      return;
    }
    // "N" var som helst utanför fält: ny verifikation
    if (!e.ctrlKey && !e.metaKey && !e.altKey && (e.key === "n" || e.key === "N") &&
        !/^(INPUT|SELECT|TEXTAREA)$/.test(t.tagName) && !t.isContentEditable && document.body.classList.contains("app")) {
      var lank = $(".ny-knapp");
      if (lank) { e.preventDefault(); lank.click(); }
    }
  });

  // ---------------------------------------------------------- snabbmall
  function mallBerakna() {
    var belopp = tillOre($("#m_belopp").value);
    var konto = kontoNr($("#m_konto").value);
    var sats = parseInt($("#m_sats").value, 10);
    var inkl = $("#m_inkl").value === "inkl";
    var intakt = $("#m_typ").value === "intakt";
    var mot = parseInt($("#m_mot").value, 10);
    if (!belopp || isNaN(belopp) || !konto) return null;
    var netto, moms;
    if (sats === 0) { netto = belopp; moms = 0; }
    else if (inkl) { var d = delaBrutto(belopp, sats); netto = d.netto; moms = d.moms; }
    else { netto = belopp; moms = Math.round(belopp * sats / 100); }
    var rader = [{ konto: konto, belopp: netto, sida: intakt ? "kredit" : "debet", sats: sats || null }];
    if (moms) rader.push({ konto: momsKonto(intakt ? 3000 : 4000, sats), belopp: moms, sida: intakt ? "kredit" : "debet", sats: sats });
    rader.push({ konto: mot, belopp: netto + moms, sida: intakt ? "debet" : "kredit", sats: null });
    return rader;
  }
  function mallForhands() {
    var el = $("#m_forhands");
    if (!el) return;
    var r = mallBerakna();
    el.textContent = r ? r.map(function (x) { return x.konto + " " + (x.sida === "debet" ? "D " : "K ") + kr(x.belopp); }).join("   ·   ") : "Ange belopp och konto.";
  }
  function mallFyll() {
    var r = mallBerakna();
    if (!r) { mallForhands(); $("#m_belopp").focus(); return; }
    var body = $("#rader");
    body.innerHTML = "";
    r.forEach(function (x) {
      var tr = laggTillRad(false);
      $("input.konto", tr).value = x.konto;
      $("input." + x.sida, tr).value = krFalt(x.belopp);
      // momssats på intäkt-/kostnadsraden och momsraden (för momsrapporten)
      if (x.sats && x.konto !== parseInt($("#m_mot").value, 10)) $("select.moms", tr).value = String(x.sats);
      uppdateraRad(tr);
    });
    laggTillRad(false);
    uppdateraBalans();
    if (!$("#beskrivning").value) $("#beskrivning").focus(); else $("#spara").focus();
  }

  // ------------------------------------------------------ smarta förslag
  var forslagTimer = null;
  function hamtaForslag() {
    clearTimeout(forslagTimer);
    forslagTimer = setTimeout(function () {
      var box = $("#forslag"), text = ($("#beskrivning") || {}).value || "";
      if (!box) return;
      if (text.trim().length < 3) { box.innerHTML = ""; return; }
      fetch("/org/suggest?text=" + encodeURIComponent(text.trim()), { credentials: "same-origin" })
        .then(function (r) { return r.ok ? r.json() : { forslag: [] }; })
        .then(function (data) {
          var f = data.forslag || [];
          box.innerHTML = "";
          if (!f.length) return;
          box.appendChild(document.createTextNode("Förslag:"));
          f.forEach(function (s) {
            var b = document.createElement("button");
            b.type = "button"; b.className = "chip";
            b.setAttribute("data-konto", s.konto);
            b.setAttribute("data-moms", s.moms_sats === null || s.moms_sats === undefined ? "" : s.moms_sats);
            b.title = (s.kallor || []).join(" · ");
            b.textContent = s.konto + " " + s.namn + (s.moms_sats ? " · " + s.moms_sats + " %" : "");
            box.appendChild(b);
          });
        })
        .catch(function () { /* förslag är en bonus: tyst vid nätfel */ });
    }, 350);
  }
  function anvandForslag(chip) {
    // fyll första rad utan konto (eller den som senast hade fokus)
    var mal = $$("#rader input.konto").filter(function (i) { return !i.value; })[0] || laggTillRad(false).querySelector("input.konto");
    mal.value = chip.getAttribute("data-konto");
    var tr = mal.closest("tr.rad");
    var moms = chip.getAttribute("data-moms");
    if (moms) $("select.moms", tr).value = moms;
    uppdateraRad(tr);
    uppdateraBalans();
    var mk = $("#m_konto");
    if (mk && !mk.value) { mk.value = chip.getAttribute("data-konto"); mallForhands(); }
    $("input.debet", tr).focus();
  }

  // ------------------------------------------------------ periodiseringar
  function initPerform(root) {
    var form = $("#perform", root);
    if (!form) return;
    perUppdatera(true);
  }
  function perDagEfter(iso) {
    var d = new Date(iso + "T12:00:00");
    if (isNaN(d)) return "";
    d.setDate(d.getDate() + 1);
    return d.toISOString().slice(0, 10);
  }
  function perUppdatera(forsta) {
    var form = $("#perform");
    if (!form) return;
    var typ = $("input[name=typ]:checked", form);
    if (!typ) return;
    var intakt = typ.getAttribute("data-resultat") === "intakt";
    var balansDebet = !!typ.getAttribute("data-balans-debet");
    $("#p_resultat_etikett").textContent = intakt ? "Intäktskonto" : "Kostnadskonto";
    $("#p_resultat").placeholder = intakt ? "t.ex. 3001" : "t.ex. 5010";
    // balanskonton: visa bara de som hör till typen
    var sel = $("#p_balans"), valt = sel.selectedOptions[0];
    var synligt = false;
    $$("option", sel).forEach(function (o) {
      var match = o.getAttribute("data-typ") === typ.value;
      o.hidden = !match; o.disabled = !match;
      if (match && valt === o) synligt = true;
    });
    if (!synligt) {
      var std = $$("option", sel).filter(function (o) { return o.getAttribute("data-typ") === typ.value && o.value === typ.getAttribute("data-standard"); })[0];
      if (std) sel.value = std.value;
    }
    // återföringsdatum följer periodens datum tills användaren ändrar det själv
    var ad = $("#p_aterfor_datum");
    if (ad && (!ad.value || ad.getAttribute("data-auto") === "1")) {
      ad.value = perDagEfter($("#p_datum").value);
      ad.setAttribute("data-auto", "1");
    }
    // kontonamn + förhandsvisning av konteringen
    var rk = kontoNr($("#p_resultat").value);
    var opt = rk ? $("#resultatkonton option[value='" + rk + "']") : null;
    var namnEl = $("#p_resultat_namn");
    namnEl.textContent = rk ? (opt ? opt.textContent : "Okänt konto") : "";
    namnEl.classList.toggle("okand", !!rk && !opt);
    var belopp = tillOre($("#p_belopp").value);
    var fh = $("#p_forhands");
    if (rk && belopp > 0 && !isNaN(belopp)) {
      var bk = sel.value, b = kr(belopp);
      var debet = balansDebet ? bk : rk, kredit = balansDebet ? rk : bk;
      var txt = "Debet " + debet + " " + b + " / Kredit " + kredit + " " + b;
      if ($("#p_aterfor").checked && ad.value) txt += "   ·   återförs " + ad.value + ": Debet " + kredit + " / Kredit " + debet;
      fh.textContent = txt;
    } else {
      fh.textContent = "Fyll i belopp och konto så visas konteringen.";
    }
  }
  document.addEventListener("input", function (e) {
    if (e.target.closest && e.target.closest("#perform")) {
      if (e.target.id === "p_aterfor_datum") e.target.setAttribute("data-auto", "0");
      perUppdatera(false);
    }
  });
  document.addEventListener("change", function (e) {
    if (e.target.closest && e.target.closest("#perform")) perUppdatera(false);
  });

  // ------------------------------------------------ anläggningstillgångar
  function tgUppdatera() {
    var cb = $("#t_inkop"), falt = $("#t_inkop_falt");
    if (cb && falt) falt.hidden = !cb.checked;
  }
  document.addEventListener("change", function (e) {
    if (e.target.id === "t_inkop") tgUppdatera();
    if (e.target.id === "t_kategori") {
      var o = e.target.selectedOptions[0], ls = $("#t_livslangd");
      if (o && ls) ls.value = o.getAttribute("data-ar");
    }
  });

  // ------------------------------------------------------------ reskontra
  function forfalloAuto() {
    var fd = $("#r_fakturadatum"), ff = $("#r_forfallo");
    if (!fd || !ff) return;
    if (ff.value && ff.getAttribute("data-auto") !== "1") return;
    var d = new Date(fd.value + "T12:00:00");
    if (isNaN(d)) return;
    d.setDate(d.getDate() + 30);
    ff.value = d.toISOString().slice(0, 10);
    ff.setAttribute("data-auto", "1");
  }
  document.addEventListener("change", function (e) {
    if (e.target.id === "r_fakturadatum") forfalloAuto();
    if (e.target.id === "r_forfallo") e.target.setAttribute("data-auto", "0");
  });

  // ------------------------------------------------------- kontoplan-sök
  document.addEventListener("input", function (e) {
    if (e.target.id !== "kontosok") return;
    var q = e.target.value.trim().toLowerCase();
    var synliga = 0;
    $$("#kontotabell tbody tr").forEach(function (tr) {
      var match = !q || tr.textContent.toLowerCase().indexOf(q) !== -1;
      tr.hidden = !match;
      if (match) synliga++;
    });
    var r = $("#kontoraknare");
    if (r) r.textContent = synliga;
  });

  // ------------------------------------------------------------- boot
  function boot(root) {
    kontoNamn = null;
    initVerform(root || document);
    initPerform(root || document);
    tgUppdatera();
    forfalloAuto();
    var sok = $("#kontosok", root);
    if (sok && sok.value) sok.dispatchEvent(new Event("input", { bubbles: true }));
    // toasts försvinner efter en stund (fel ligger kvar)
    $$(".toast.ok", root).forEach(function (t) { setTimeout(function () { t.style.transition = "opacity .4s"; t.style.opacity = "0"; setTimeout(function () { t.remove(); }, 400); }, 6000); });
  }
  if (window.htmx) { htmx.onLoad(boot); }
  else { document.addEventListener("DOMContentLoaded", function () { boot(document); }); }
})();
