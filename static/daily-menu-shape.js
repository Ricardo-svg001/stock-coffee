// Port of PR #35 onto the current production tree without replaying its old branch history.
// Enhances the existing Today’s Menu share templates from the same 20/60-session
// return-shape figures already rendered on the market home page.

(function () {
  "use strict";

  function numberFrom(text) {
    const match = String(text || "").replace(/,/g, "").match(/[+-]?\d+(?:\.\d+)?/);
    return match ? Number(match[0]) : null;
  }

  function momentValue(card, labels) {
    const moments = card.querySelectorAll(".market-return-moment");
    for (const el of moments) {
      const text = el.textContent || "";
      if (labels.some((label) => text.includes(label))) {
        return numberFrom(el.querySelector("b")?.textContent || "");
      }
    }
    return null;
  }

  function returnValue(card, labels) {
    const items = card.querySelectorAll(".market-return-med-item");
    for (const el of items) {
      const text = el.textContent || "";
      if (labels.some((label) => text.includes(label))) {
        return numberFrom(el.querySelector("b")?.textContent || "");
      }
    }
    return null;
  }

  function parseCard(card) {
    const header = card.querySelector("header")?.textContent || "";
    const daysMatch = header.match(/(?:過去\s*)?(20|60)(?:\s*個交易日|\s*sessions)?/i);
    if (!daysMatch) return null;

    const row = {
      days: Number(daysMatch[1]),
      std_return: numberFrom(card.querySelector(".market-return-stddev b")?.textContent || ""),
      iqr_return: momentValue(card, ["IQR"]),
      kurt_return: momentValue(card, ["峰度", "Kurtosis"]),
      skew_return: momentValue(card, ["偏態", "Skewness"]),
      median_return: returnValue(card, ["中位報酬", "Median return"]),
      mean_return: returnValue(card, ["平均報酬", "Mean return"]),
    };

    if ([row.std_return, row.iqr_return, row.kurt_return, row.skew_return]
        .some((value) => !Number.isFinite(value))) return null;
    return row;
  }

  function kurtReading(kurt, en) {
    const k = Number(kurt);
    if (k < 1) return en ? "Normal / mild" : "正常／不明顯";
    if (k < 3) return en ? "Elevated" : "偏高";
    if (k < 5) return en ? "High" : "高";
    if (k <= 10) return en ? "Very high" : "很高";
    return en ? "Extreme" : "極高";
  }

  function kurtHint(kurt, en) {
    const k = Number(kurt);
    if (k < 1) return en ? "tails are not especially heavy" : "尾部沒有特別突出";
    if (k < 3) return en ? "fat tails are beginning to appear" : "開始有厚尾";
    if (k < 5) return en ? "fat tails are clear" : "厚尾明顯";
    if (k <= 10) return en ? "extreme moves stand out" : "極端行情明顯";
    return en ? "extreme moves are very pronounced" : "極端行情非常突出";
  }

  function skewReading(skew, en) {
    const s = Number(skew);
    const strong = Math.abs(s) >= 1;
    if (Math.abs(s) < 0.3) return en ? "Roughly symmetric" : "大致對稱";
    if (s > 0) return en ? (strong ? "Clearly upside-skewed" : "Upside-skewed")
      : (strong ? "明顯偏暴漲" : "偏暴漲");
    return en ? (strong ? "Clearly downside-skewed" : "Downside-skewed")
      : (strong ? "明顯偏暴跌" : "偏暴跌");
  }

  function shapeLean(skew, en) {
    const s = Number(skew);
    if (Math.abs(s) < 0.3) return en ? "the extremes are roughly balanced" : "兩邊的極端大致對稱";
    if (s > 0) return en
      ? "those extremes lean toward sharp rallies rather than selloffs"
      : "這些極端比較偏向大漲而不是大跌";
    return en
      ? "those extremes lean toward sharp selloffs rather than rallies"
      : "這些極端比較偏向大跌而不是大漲";
  }

  function shapeCoda(kurt, skew, en) {
    const k = Number(kurt), s = Number(skew);
    if (k <= 10) return "";
    if (s <= -0.3) return en
      ? "Most names still sit in the middle, but a left-tail drop can pull the picture apart."
      : "多數股票仍落在中間區間，但左尾一旦出現，會把畫面拉開。";
    if (s >= 0.3) return en
      ? "Most names still sit in the middle, but a right-tail rally can pull the picture apart."
      : "多數股票仍落在中間區間，但右尾的暴漲會把畫面拉開。";
    return en
      ? "Most names still sit in the middle, while extremes on both sides stretch the tails."
      : "多數股票仍落在中間區間，兩側極端都會把尾巴拉長。";
  }

  function meanNote(row, en) {
    if (!Number.isFinite(row.mean_return) || !Number.isFinite(row.median_return)) return "";
    const mean = Number(row.mean_return), med = Number(row.median_return);
    if (Math.abs(mean - med) < 0.3) return "";
    const meanText = `${mean >= 0 ? "+" : ""}${mean.toFixed(2)}%`;
    const medText = `${med >= 0 ? "+" : ""}${med.toFixed(2)}%`;
    if (mean < med) return en
      ? `Mean return ${meanText} versus median ${medText} — the left tail is pulling the average down.`
      : `平均報酬 ${meanText}、中位報酬 ${medText}，平均被左尾往下拉。`;
    return en
      ? `Mean return ${meanText} versus median ${medText} — the right tail is pulling the average up.`
      : `平均報酬 ${meanText}、中位報酬 ${medText}，平均被右尾往上拉。`;
  }

  function shortCopy(row, en) {
    if (!row) return "";
    const k = `${row.kurt_return >= 0 ? "+" : ""}${row.kurt_return.toFixed(2)}`;
    const s = `${row.skew_return >= 0 ? "+" : ""}${row.skew_return.toFixed(2)}`;
    if (en) {
      return `${row.days}-session return shape: σ ${row.std_return.toFixed(2)}% (overall dispersion), `
        + `IQR ${row.iqr_return.toFixed(2)}% (middle 50% width). `
        + `Kurtosis ${k} (${kurtReading(row.kurt_return, true)}), ${kurtHint(row.kurt_return, true)}; `
        + `skewness ${s} (${skewReading(row.skew_return, true)}), ${shapeLean(row.skew_return, true)}.`;
    }
    return `近${row.days}日報酬形狀：σ ${row.std_return.toFixed(2)}%（整體離散）、`
      + `IQR ${row.iqr_return.toFixed(2)}%（中間一半寬度）。`
      + `峰度 ${k}（${kurtReading(row.kurt_return, false)}），${kurtHint(row.kurt_return, false)}；`
      + `偏態 ${s}（${skewReading(row.skew_return, false)}），${shapeLean(row.skew_return, false)}。`;
  }

  function fullCopy(row, en) {
    if (!row) return "";
    const k = `${row.kurt_return >= 0 ? "+" : ""}${row.kurt_return.toFixed(2)}`;
    const s = `${row.skew_return >= 0 ? "+" : ""}${row.skew_return.toFixed(2)}`;
    const coda = shapeCoda(row.kurt_return, row.skew_return, en);
    const mean = meanNote(row, en);
    if (en) {
      return `Over the past ${row.days} sessions, overall dispersion (σ) was ${row.std_return.toFixed(2)}% `
        + `and the middle-50% width (IQR) was ${row.iqr_return.toFixed(2)}%. `
        + `Kurtosis reached ${k} (${kurtReading(row.kurt_return, true)}), so ${kurtHint(row.kurt_return, true)}; `
        + `skewness is ${s} (${skewReading(row.skew_return, true)}), so ${shapeLean(row.skew_return, true)}. `
        + `${coda ? `${coda} ` : ""}${mean ? `${mean} ` : ""}`
        + "These figures describe the realised return shape only — not a forecast.";
    }
    return `近${row.days}個交易日，個股報酬的整體離散（σ）是 ${row.std_return.toFixed(2)}%，`
      + `中間一半的寬度（IQR）是 ${row.iqr_return.toFixed(2)}%。`
      + `峰度來到 ${k}（${kurtReading(row.kurt_return, false)}），${kurtHint(row.kurt_return, false)}；`
      + `偏態是 ${s}（${skewReading(row.skew_return, false)}），${shapeLean(row.skew_return, false)}。`
      + `${coda}${mean}數字只描述已實現的報酬形狀，不是預測。`;
  }

  function compactCopy(row, en) {
    if (!row) return "";
    const k = `${row.kurt_return >= 0 ? "+" : ""}${row.kurt_return.toFixed(2)}`;
    const s = `${row.skew_return >= 0 ? "+" : ""}${row.skew_return.toFixed(2)}`;
    return en
      ? `${row.days} sessions: σ ${row.std_return.toFixed(2)}%, IQR ${row.iqr_return.toFixed(2)}%; `
        + `kurtosis ${k} (${kurtReading(row.kurt_return, true)}), skewness ${s} (${skewReading(row.skew_return, true)}).`
      : `近${row.days}日：σ ${row.std_return.toFixed(2)}%、IQR ${row.iqr_return.toFixed(2)}%；`
        + `峰度 ${k}（${kurtReading(row.kurt_return, false)}）、偏態 ${s}（${skewReading(row.skew_return, false)}）。`;
  }

  function insertShort(template, short, en) {
    if (!short || template.includes(en ? "return shape: σ" : "報酬形狀：σ")) return template;
    const marker = en ? /(^60 sessions:[^\n]*\n)/m : /(^60日：[^\n]*\n)/m;
    if (!marker.test(template)) return template;
    return template.replace(marker, `$1${short}\n`);
  }

  function insertSection(template, section, en) {
    if (!section || template.includes(en ? "【Return shape】" : "【報酬分布】")) return template;
    const marker = en ? "【Today’s screen】" : "【今日篩選】";
    if (!template.includes(marker)) return template;
    return template.replace(marker, `${section}\n${marker}`);
  }

  function enhance() {
    const root = document.getElementById("dailyMenuShare");
    if (!root) return;
    const rows = {};
    document.querySelectorAll(".market-return-card").forEach((card) => {
      const row = parseCard(card);
      if (row) rows[row.days] = row;
    });
    const primary = rows[20] || rows[60];
    if (!primary) return;

    const shortZh = shortCopy(primary, false);
    const shortEn = shortCopy(primary, true);
    const full20Zh = fullCopy(rows[20], false);
    const full20En = fullCopy(rows[20], true);
    const line60Zh = compactCopy(rows[60], false);
    const line60En = compactCopy(rows[60], true);
    const sectionZh = ["【報酬分布】", full20Zh, line60Zh].filter(Boolean).join("\n");
    const sectionEn = ["【Return shape】", full20En, line60En].filter(Boolean).join("\n");

    root.setAttribute("data-template-1", insertShort(root.getAttribute("data-template-1") || "", shortZh, false));
    root.setAttribute("data-template-1-en", insertShort(root.getAttribute("data-template-1-en") || "", shortEn, true));
    root.setAttribute("data-template-2", insertSection(root.getAttribute("data-template-2") || "", sectionZh, false));
    root.setAttribute("data-template-2-en", insertSection(root.getAttribute("data-template-2-en") || "", sectionEn, true));

    const selected = root.querySelector('[data-template][aria-pressed="true"]')?.dataset.template || "1";
    const isEn = (typeof window.LANG !== "undefined" && window.LANG === "en")
      || document.documentElement.lang.toLowerCase().startsWith("en");
    const text = document.getElementById("dailyMenuText");
    if (text) text.value = root.getAttribute(`data-template-${selected}${isEn ? "-en" : ""}`) || "";
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", enhance, { once: true });
  else enhance();
})();
