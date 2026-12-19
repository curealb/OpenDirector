import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { launchBrowser } from "../tests/browser/engine.mjs";
import { renderDownloadPage } from "./build.mjs";
import { resolveAtomGitMirror, versionOrder } from "./installers.mjs";
import { messages } from "./messages.mjs";

const entryUrl = process.env.WEBSITE_URL ?? "http://127.0.0.1:8780/OpenDirector/";
const repository = "https://github.com/ThinkFlowLab/OpenDirector";
const canonicalRoot = "https://thinkflowlab.github.io/OpenDirector/";
const atomgitMirror = resolveAtomGitMirror();
const preferenceKey = "opendirector.website.locale";
const locales = [
  {
    lang: "en-US",
    url: new URL("en/", entryUrl).href,
    canonical: new URL("en/", canonicalRoot).href,
    title: "OpenDirector — Open-Source AI Video Harness & Editor",
    tagline: /create videos with your AI agent/i,
    description: /local-first, open-source AI video harness for multimodal creation/i,
    intro: /local-first.*video harness.*multimodal creation.*canvas.*timeline/i,
    workflowIntro: "Share a project with your agent. Ask the agent to generate assets. You can then edit them on the canvas or timeline.",
    agentAccess: /any local agent with shell access.*opendirector CLI/i,
    leak: /[\u3400-\u9fff]/,
    downloadLabel: "Download OpenDirector",
    guide: "installation.md",
    notesLabel: "release notes",
    testLabel: "Test build",
    contact: "Contact us",
    shot: /Bedtime/,
  },
  {
    lang: "zh-CN",
    url: new URL("zh-cn/", entryUrl).href,
    canonical: new URL("zh-cn/", canonicalRoot).href,
    title: "OpenDirector — 开源 AI 视频创作工作台与剪辑工具",
    tagline: /和 Agent 一起创作视频/,
    description: /本地优先.*开源.*AI.*多模态创作工具.*Video Harness/,
    intro: /本地优先.*多模态创作工具.*Video Harness.*画布.*时间线/,
    workflowIntro: "和 Agent 共用一个工程。让 Agent 生成素材后，你可以在画布和时间线上继续编辑。",
    agentAccess: /任何能运行本机命令的 Agent.*opendirector CLI/,
    leak: englishOnlyPhrases(),
    downloadLabel: "下载 OpenDirector",
    guide: "installation.zh-CN.md",
    notesLabel: "发布说明",
    testLabel: "测试版",
    contact: "联系我们",
    shot: /哄孩子入睡/,
  },
];
const [english, chinese] = locales;
const alternateUrls = { en: english.canonical, "zh-CN": chinese.canonical, "x-default": canonicalRoot };
const filmUrl = new URL("film/we-can-still-win.mp4", entryUrl).href;
const motionUrl = new URL("motion/motion-studio-demo.mp4", entryUrl).href;
const promoUrl = new URL("promo/promo.mp4", entryUrl).href;
const promoPosterUrl = new URL("promo/poster.jpg", entryUrl).href;
const sectionIds = ["promo", "workflow", "features", "motion-studio", "film", "news", "install", "community"];
const viewports = [{ width: 1440, height: 900 }, { width: 820, height: 1180 }, { width: 390, height: 844 }];

function shape(value) {
  if (Array.isArray(value)) return value.map(shape);
  if (value && typeof value === "object") return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, shape(item)]));
  return typeof value;
}

function englishOnlyPhrases() {
  const chinese = JSON.stringify(messages["zh-CN"]);
  const phrases = new Set();
  const visit = (value) => {
    if (typeof value === "string") {
      if (/[A-Za-z]/.test(value) && !/[\u3400-\u9fff]/.test(value) && !chinese.includes(JSON.stringify(value).slice(1, -1))) phrases.add(value);
    } else if (Array.isArray(value)) {
      value.forEach(visit);
    } else if (value && typeof value === "object") {
      Object.values(value).forEach(visit);
    }
  };
  visit(messages["en-US"]);
  return [...phrases];
}

function documentLanguage(text) {
  const chinese = (text.match(/[\u3400-\u9fff]/g) ?? []).length;
  const latin = (text.match(/[A-Za-z]/g) ?? []).length;
  return chinese / (chinese + latin) > 0.05 ? "zh-CN" : "en-US";
}

assert.deepEqual(Object.keys(messages["en-US"]).sort(), Object.keys(messages["zh-CN"]).sort());
assert.deepEqual(shape(messages["en-US"]), shape(messages["zh-CN"]));
assert.deepEqual(
  messages["en-US"].features.map(({ icon, span }) => [icon, span]),
  messages["zh-CN"].features.map(({ icon, span }) => [icon, span]),
);
assert.deepEqual(
  messages["en-US"].news.map(({ version, date, iso }) => [version, date, iso]),
  messages["zh-CN"].news.map(({ version, date, iso }) => [version, date, iso]),
);
assert.ok(chinese.leak.includes("Contact us") && chinese.leak.includes("Get started"));

async function assertPageLanguage(page, locale, expectedUrl = locale.url) {
  assert.equal(page.url(), expectedUrl);
  assert.equal(await page.locator("html").getAttribute("lang"), locale.lang);
  assert.equal(await page.title(), locale.title);
  assert.match(await page.locator(".hero .tagline").innerText(), locale.tagline);
}

async function assertPageMetadata(page, canonical, expectedAlternates = alternateUrls) {
  assert.equal(await page.locator('head link[rel="canonical"]').getAttribute("href"), canonical);
  const alternates = await page.locator('head link[rel="alternate"][hreflang]').evaluateAll(links =>
    links.map(link => [link.hreflang, link.getAttribute("href")]),
  );
  assert.equal(alternates.length, Object.keys(expectedAlternates).length);
  assert.deepEqual(Object.fromEntries(alternates), expectedAlternates);
}

function languageLink(page, locale) {
  return page.locator(`a[data-lang="${locale.lang}"]`);
}

async function assertPreference(page, expected) {
  assert.equal(await page.evaluate(key => localStorage.getItem(key), preferenceKey), expected);
}

async function setPreference(page, value) {
  await page.evaluate(({ key, value }) => localStorage.setItem(key, value), { key: preferenceKey, value });
}

async function checkStaticDownloads(page, locale) {
  const links = await page.locator(".hero details a[data-system]").all();
  const notes = new Set();
  const official = new Set();
  const downloads = [];
  if (links.length) {
    await page.locator(".hero summary").click();
    for (const link of links) {
      assert.ok(await link.isVisible());
      const href = await link.getAttribute("href");
      const asset = new URL(href);
      const detail = await link.locator("small").innerText();
      const isTest = detail.includes(locale.testLabel);
      const expectedOrigin = locale.lang === "zh-CN" && atomgitMirror && !isTest
        ? "https://atomgit.com"
        : "https://github.com";
      assert.equal(asset.origin, expectedOrigin);
      const parts = asset.pathname.match(/^(.+\/releases)\/download\/([^/]+)\/.+\.(dmg|exe)$/);
      assert.ok(parts, href);
      const expectedRepository = isTest
        ? "FayeSpica/OpenDirector"
        : locale.lang === "zh-CN" && atomgitMirror
          ? `${atomgitMirror.owner}/${atomgitMirror.repo}`
          : "ThinkFlowLab/OpenDirector";
      assert.equal(parts[1], `/${expectedRepository}/releases`, href);
      assert.ok(detail.includes(decodeURIComponent(parts[2])));
      const notesUrl = `https://github.com/${isTest ? "FayeSpica" : "ThinkFlowLab"}/OpenDirector/releases/tag/${parts[2]}`;
      notes.add(notesUrl);
      if (!isTest) official.add(notesUrl);
      downloads.push(href);
    }
  } else {
    assert.equal(await page.locator(".hero summary").isVisible(), false);
    assert.equal(await page.locator(".hero .actions > a.primary").getAttribute("href"), "#install-heading");
  }
  const installDownloads = await page.locator(".install .desktop-button[data-system]").evaluateAll(anchors =>
    anchors.map(anchor => anchor.getAttribute("href")));
  assert.deepEqual(installDownloads, downloads);
  const footnotes = await page.locator(".footer a[href*='/releases/']").evaluateAll(anchors => anchors.map(a => a.href));
  assert.deepEqual(new Set(footnotes), notes);
  const badge = page.locator(".hero .eyebrow");
  const latest = [...official].sort((a, b) => versionOrder.compare(b.split("/").pop(), a.split("/").pop()))[0];
  if (latest) {
    assert.equal(await badge.getAttribute("href"), latest);
    assert.ok((await badge.innerText()).includes(latest.split("/").pop()));
  } else {
    assert.equal(await badge.isVisible(), false);
  }
  return { downloads, latest: latest ? latest.split("/").pop() : null };
}

const browser = await launchBrowser();
try {
  const staticPage = await browser.newPage({ javaScriptEnabled: false, reducedMotion: "reduce" });
  const entryResponse = await staticPage.goto(entryUrl);
  assert.equal(entryResponse.status(), 200);
  assert.equal(staticPage.url(), entryUrl);
  await assertPageMetadata(staticPage, canonicalRoot);
  for (const locale of locales) {
    const link = languageLink(staticPage, locale);
    assert.ok(await link.isVisible());
    assert.equal(await link.evaluate(anchor => anchor.href), locale.url);
  }
  await languageLink(staticPage, chinese).click();
  await assertPageLanguage(staticPage, chinese);

  const staticDownloads = new Map();
  const descriptions = new Set();
  for (const locale of locales) {
    const otherLocale = locales.find(other => other !== locale);
    const response = await staticPage.goto(locale.url);
    assert.equal(response.status(), 200);
    assert.doesNotMatch(await response.text(), /\{\{[^{}]+\}\}/);
    await assertPageLanguage(staticPage, locale);
    assert.equal(await staticPage.locator("h1").innerText(), "OpenDirector");
    assert.match(await staticPage.locator(".hero .intro").innerText(), locale.intro);
    assert.equal(await staticPage.locator("p#workflow").innerText(), locale.workflowIntro);
    const featuresText = await staticPage.locator("#features").innerText();
    assert.match(featuresText, /creative harness/i);
    assert.match(featuresText, locale.agentAccess);
    const bodyText = await staticPage.evaluate(() => {
      const clone = document.body.cloneNode(true);
      for (const node of clone.querySelectorAll(".languages")) node.remove();
      const parts = [clone.textContent];
      for (const node of clone.querySelectorAll("*")) {
        for (const name of ["aria-label", "alt", "title"]) {
          const value = node.getAttribute(name);
          if (value) parts.push(` ${value} `);
        }
      }
      return parts.join("\n");
    });
    for (const phrase of [locale.leak].flat()) {
      if (phrase instanceof RegExp) assert.doesNotMatch(bodyText, phrase);
      else assert.ok(!bodyText.includes(phrase), `leaked "${phrase}" on ${locale.lang}`);
    }
    const description = await staticPage.locator('head meta[name="description"]').getAttribute("content");
    assert.match(description ?? "", locale.description);
    assert.match(description, /Kling 4\.5 Preview/);
    assert.equal(await staticPage.locator('meta[property="og:description"]').getAttribute("content"), description);
    assert.ok((await staticPage.locator(".hero-cloud-models li").allTextContents()).includes("Kling 4.5 Preview"));
    assert.equal(await staticPage.locator(".card").filter({ hasText: /MOSS-Image.*YuE2-3B/ }).count(), 1);
    descriptions.add(description);
    await assertPageMetadata(staticPage, locale.canonical);
    for (const target of ["download", ...sectionIds]) {
      assert.equal(await staticPage.locator(`#${target}`).count(), 1, target);
    }
    assert.ok(await staticPage.getByRole("navigation", { name: messages[locale.lang].navigation, exact: true })
      .getByRole("link", { name: locale === english ? "Guides" : "指南", exact: true }).isVisible());
    assert.equal(await staticPage.locator('.preview a[href="#film"]').count(), 1);
    assert.equal(await staticPage.locator(`.hero-cta > a[href="${repository}"]`).count(), 1);
    assert.equal(await staticPage.locator("#workflow-heading, .steps").count(), 0);
    assert.equal(await staticPage.locator(".card").count(), 8);
    assert.equal(await staticPage.locator(".news-card").count(), messages[locale.lang].news.length);
    assert.equal(await staticPage.locator(".doc-list a").count(), messages[locale.lang].docs.length);
    const documents = await staticPage.locator(".doc-list a").evaluateAll(links => links.map(link => ({
      href: link.getAttribute("href"),
      hreflang: link.getAttribute("hreflang"),
      title: link.querySelector("strong").textContent,
    })));
    for (const { href, hreflang, title } of documents) {
      const path = href.replace(`${repository}/blob/main/`, "").split("#")[0];
      const detected = documentLanguage(await readFile(new URL(`../${path}`, import.meta.url), "utf8"));
      assert.equal(hreflang, detected, `${path} is ${detected}`);
      if (detected !== locale.lang) {
        assert.ok(title.includes(locale.lang === "zh-CN" ? "英文" : "Chinese"), `${path} needs a language label on ${locale.lang}`);
      }
    }
    assert.equal(await staticPage.locator(".install .method").count(), 5);
    assert.equal(
      await staticPage.locator('.install a[href*="/plugins/deepseek-harness/"]').getAttribute("href"),
      `${repository}/blob/main/plugins/deepseek-harness/README${locale.lang === "zh-CN" ? ".zh-CN" : ""}.md`,
    );
    const pipMethod = staticPage.locator(".install .method").nth(1);
    assert.equal(await pipMethod.locator(".install-snippet code").innerText(), "pip install opendirector");
    assert.equal(await pipMethod.locator("p code").innerText(), "opendirector serve");
    const guideImage = staticPage.locator(".install .guide-preview img");
    assert.equal(await guideImage.evaluate(image => image.naturalWidth), 1600);
    assert.equal(await staticPage.locator(".install .guide-preview").isVisible(), false);
    await staticPage.locator(".install .guide-link").hover();
    assert.equal(await staticPage.locator(".install .guide-preview").isVisible(), true);
    assert.equal(await staticPage.locator(".studio-points li").count(), 4);
    assert.equal(await staticPage.locator(".join h3").innerText(), locale.contact);
    assert.equal(await staticPage.locator(".footer-links h3").nth(2).innerText(), locale.contact);
    for (const card of await staticPage.locator(".news-card").all()) {
      assert.match(await card.getAttribute("href"), /^https:\/\/github\.com\/ThinkFlowLab\/OpenDirector\/releases\/tag\/v\d+\.\d+\.\d+$/);
    }
    const heroPosterSize = await staticPage.locator(".hero-backdrop img").evaluate(image => [image.naturalWidth, image.naturalHeight]);
    assert.deepEqual(heroPosterSize, [2720, 1530]);
    assert.equal(await staticPage.locator(".film-player video").evaluate(video => video.src), filmUrl);
    assert.equal(await staticPage.locator(".studio-video video").evaluate(video => video.src), motionUrl);
    assert.equal(await staticPage.locator(".promo-video video").evaluate(video => video.src), promoUrl);
    assert.equal(await staticPage.locator(".promo-video video").evaluate(video => video.poster), promoPosterUrl);
    const promoPosterResponse = await staticPage.request.get(promoPosterUrl);
    assert.equal(promoPosterResponse.status(), 200);
    assert.ok((await promoPosterResponse.body()).length > 0);
    assert.equal(
      await staticPage.locator('.install a[href*="/docs/guides/installation"][href$=".md"]').getAttribute("href"),
      `${repository}/blob/main/docs/guides/${locale.guide}`,
    );
    for (const section of await staticPage.locator("[data-reveal]").all()) {
      assert.equal(await section.evaluate(element => getComputedStyle(element).opacity), "1");
    }
    const { downloads, latest } = await checkStaticDownloads(staticPage, locale);
    staticDownloads.set(locale.lang, downloads);
    if (latest) {
      const newest = messages[locale.lang].news[0].version;
      assert.ok(versionOrder.compare(newest, latest) <= 0, `Releases lists ${newest} but the latest release is ${latest}`);
      if (versionOrder.compare(newest, latest) < 0) {
        console.warn(`website: the Releases list starts at ${newest}; the latest published release is ${latest}`);
      }
    }
    const switchLink = languageLink(staticPage, otherLocale);
    assert.equal(await switchLink.evaluate(link => link.href), otherLocale.url);
    const currentLink = staticPage.locator('a[aria-current="page"][data-lang]');
    assert.equal(await currentLink.getAttribute("data-lang"), locale.lang);
    assert.equal(await currentLink.evaluate(link => link.href), locale.url);
    await switchLink.click();
    await assertPageLanguage(staticPage, otherLocale);
  }
  assert.equal(descriptions.size, locales.length);
  const englishDownloads = staticDownloads.get("en-US");
  const chineseDownloads = staticDownloads.get("zh-CN");
  assert.equal(chineseDownloads.length, englishDownloads.length);
  if (atomgitMirror) {
    const asset = href => new URL(href).pathname.split("/releases/download/")[1] ?? null;
    assert.deepEqual(chineseDownloads.map(asset), englishDownloads.map(asset));
  } else {
    assert.deepEqual(chineseDownloads, englishDownloads);
  }

  const sitemap = await staticPage.request.get(new URL("sitemap.xml", entryUrl).href);
  assert.equal(sitemap.status(), 200);
  const listedUrls = await staticPage.evaluate(xml => {
    const document = new DOMParser().parseFromString(xml, "application/xml");
    const namespace = "http://www.sitemaps.org/schemas/sitemap/0.9";
    if (document.documentElement.localName !== "urlset" || document.documentElement.namespaceURI !== namespace) {
      throw new Error("Expected a valid sitemap URL set");
    }
    return Array.from(document.getElementsByTagNameNS(namespace, "loc"), element => element.textContent);
  }, await sitemap.text());
  const guideCases = [
    { slug: "creative-harness", english: /make an ai short film/i, chinese: /制作 AI 短片/, video: true },
    { slug: "local-minimax-h3", english: /run minimax h3 lite locally on windows/i, chinese: /在 Windows 上本地运行/, video: false },
  ];
  const expectedUrls = locales.map(locale => locale.canonical);
  const guideAlternates = path => ({
    en: new URL(path, english.canonical).href,
    "zh-CN": new URL(path, chinese.canonical).href,
    "x-default": new URL(path, english.canonical).href,
  });
  await staticPage.setViewportSize({ width: 390, height: 844 });
  for (const locale of locales) {
    const other = locale === english ? chinese : english;
    const indexUrl = new URL("guides/", locale.url).href;
    const indexCanonical = new URL("guides/", locale.canonical).href;
    const navLabel = locale === english ? "Guides" : "指南";
    expectedUrls.push(indexCanonical);

    await staticPage.goto(locale.url);
    await staticPage.getByRole("navigation", { name: messages[locale.lang].navigation, exact: true })
      .getByRole("link", { name: navLabel, exact: true }).click();
    assert.equal(staticPage.url(), indexUrl);
    assert.equal(await staticPage.locator("html").getAttribute("lang"), locale.lang);
    assert.equal(await staticPage.locator("h1").innerText(), navLabel);
    assert.equal(await staticPage.getByRole("main").getByRole("link").count(), guideCases.length);
    await assertPageMetadata(staticPage, indexCanonical, guideAlternates("guides/"));
    await languageLink(staticPage, other).click();
    assert.equal(staticPage.url(), new URL("guides/", other.url).href);
    assert.equal(await staticPage.locator("html").getAttribute("lang"), other.lang);

    for (const guide of guideCases) {
      const path = `guides/${guide.slug}/`;
      const url = new URL(path, locale.url).href;
      const canonical = new URL(path, locale.canonical).href;
      expectedUrls.push(canonical);
      await staticPage.goto(indexUrl);
      await staticPage.getByRole("main").locator(`a[href="./${guide.slug}/"]`).click();
      assert.equal(staticPage.url(), url);
      assert.equal(await staticPage.locator("html").getAttribute("lang"), locale.lang);
      assert.match(await staticPage.locator("h1").innerText(), locale === english ? guide.english : guide.chinese);
      assert.match(await staticPage.title(), /OpenDirector by ThinkFlowLab$/);
      await assertPageMetadata(staticPage, canonical, guideAlternates(path));
      assert.equal(await staticPage.locator("main section").count(), 3);
      assert.equal(await staticPage.getByRole("main").getByRole("link", { name: locale.downloadLabel, exact: true })
        .evaluate(link => link.href), new URL("#download", locale.url).href);
      if (guide.video) {
        assert.equal(await staticPage.locator("main video").evaluate(video => video.src), filmUrl);
      }
      assert.ok(await staticPage.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      await languageLink(staticPage, other).click();
      assert.equal(staticPage.url(), new URL(path, other.url).href);
      assert.equal(await staticPage.locator("html").getAttribute("lang"), other.lang);
      await staticPage.getByRole("link", { name: locale === english ? "全部指南" : "All guides", exact: true }).click();
      assert.equal(staticPage.url(), new URL("guides/", other.url).href);
    }
  }
  assert.deepEqual(listedUrls.sort(), expectedUrls.sort());
  await staticPage.close();

  const routingCases = [
    { browserLocale: "en-US", preference: null, destination: english },
    { browserLocale: "zh-TW", preference: null, destination: chinese },
    { browserLocale: "fr-FR", preference: null, destination: english },
    { browserLocale: "zh-CN", preference: "en-US", destination: english },
    { browserLocale: "en-US", preference: "zh-CN", destination: chinese },
    { browserLocale: "zh-SG", preference: "invalid", destination: chinese },
  ];
  const entrySuffix = "?utm_source=website-test#download";
  for (const { browserLocale, preference, destination } of routingCases) {
    const page = await browser.newPage({ locale: browserLocale, reducedMotion: "reduce" });
    const previousUrl = new URL("?from=previous-page", english.url).href;
    await page.goto(previousUrl);
    if (preference !== null) await setPreference(page, preference);
    await page.goto(new URL(entrySuffix, entryUrl).href, { waitUntil: "commit" });
    const destinationUrl = new URL(entrySuffix, destination.url).href;
    await page.waitForURL(destinationUrl);
    await assertPageLanguage(page, destination, destinationUrl);
    await assertPreference(page, preference);
    await page.goBack();
    await assertPageLanguage(page, english, previousUrl);
    await page.close();
  }

  for (const locale of locales) {
    const otherLocale = locales.find(other => other !== locale);
    const page = await browser.newPage({ locale: otherLocale.lang, reducedMotion: "reduce" });
    await page.addInitScript(() => {
      Object.defineProperty(navigator, "userAgentData", {
        value: { platform: "macOS", getHighEntropyValues: async () => ({ architecture: "x86", bitness: "64" }) },
      });
    });
    await page.goto(locale.url);
    await assertPageLanguage(page, locale);
    await assertPreference(page, null);
    await setPreference(page, otherLocale.lang);
    const directUrl = new URL("?utm_source=website-test#film", locale.url).href;
    await page.goto(directUrl);
    await assertPageLanguage(page, locale, directUrl);
    await assertPageMetadata(page, locale.canonical);
    await assertPreference(page, otherLocale.lang);
    await page.goto(locale.url);
    const downloads = staticDownloads.get(locale.lang);
    const menu = page.locator(".hero summary");
    if (downloads.length) {
      await menu.click();
      assert.equal(await menu.getAttribute("aria-label"), locale.downloadLabel);
      assert.equal(await page.locator(".hero .actions > a.primary").isVisible(), false);
      for (const downloadUrl of downloads) {
        assert.equal(await page.locator(`.hero details a[href="${downloadUrl}"]`).isVisible(), true);
      }
      await menu.press("Escape");
      assert.equal(await page.locator(".hero details").getAttribute("open"), null);
    } else {
      assert.equal(await page.locator(".hero .actions > a.primary").getAttribute("href"), "#install-heading");
    }

    await languageLink(page, locale).click();
    await assertPageLanguage(page, locale);
    await assertPreference(page, locale.lang);
    await page.goto(entryUrl, { waitUntil: "commit" });
    await page.waitForURL(locale.url);
    await assertPageLanguage(page, locale);

    await languageLink(page, otherLocale).click();
    await assertPageLanguage(page, otherLocale);
    await assertPreference(page, otherLocale.lang);
    const motion = page.locator(".studio-video video");
    await motion.evaluate(async video => {
      video.muted = true;
      await video.play();
    });
    await page.waitForFunction(() => document.querySelector(".studio-video video").currentTime > 0);
    await motion.evaluate(video => video.pause());
    const promo = page.locator(".promo-video video");
    await promo.evaluate(async video => {
      video.muted = true;
      await video.play();
    });
    await page.waitForFunction(() => document.querySelector(".promo-video video").currentTime > 0);
    await promo.evaluate(video => video.pause());
    await page.route(filmUrl, route => route.fulfill({ status: 404 }));
    const film = page.locator(".film-player video");
    await Promise.all([
      page.waitForRequest(filmUrl),
      page.getByRole("button", { name: otherLocale.shot }).click(),
    ]);
    await page.waitForFunction(() => document.querySelector(".film-player video").error !== null);
    assert.equal(await film.evaluate(video => video.paused), true);
    await page.close();
  }

  for (const locale of locales) {
    const narrow = await browser.newPage({ viewport: { width: 320, height: 780 }, reducedMotion: "reduce" });
    await narrow.goto(locale.url);
    const top = narrow.locator("header.top");
    const topGuides = top.getByRole("link", { name: locale === english ? "Guides" : "指南", exact: true });
    const fitsHeader = () => top.evaluate(header => {
      const { left, right } = header.getBoundingClientRect();
      return [...header.querySelectorAll(".brand, .nav-guides, .languages, .scroll-actions")]
        .filter(element => getComputedStyle(element).visibility === "visible" && element.getClientRects().length)
        .every(element => {
          const bounds = element.getBoundingClientRect();
          return bounds.left >= left - 1 && bounds.right <= right + 1;
        });
    });
    assert.ok(await topGuides.isVisible());
    assert.ok(await fitsHeader(), `${locale.lang} initial navigation fits a 320px viewport`);
    await narrow.evaluate(() => window.scrollTo(0, 850));
    await narrow.locator("header.top.is-scrolled").waitFor();
    assert.ok(await topGuides.isVisible());
    assert.ok(await fitsHeader(), `${locale.lang} compact navigation fits a 320px viewport`);
    await topGuides.click();
    assert.equal(narrow.url(), new URL("guides/", locale.url).href);
    await narrow.close();

    for (const viewport of [...viewports, { width: 2560, height: 1323 }]) {
      const page = await browser.newPage({ viewport, reducedMotion: "reduce" });
      await page.goto(locale.url);
      const size = await page.evaluate(() => ({
        scrollWidth: document.documentElement.scrollWidth,
        innerWidth: window.innerWidth,
      }));
      assert.ok(size.scrollWidth <= size.innerWidth, `${locale.lang} overflows at ${viewport.width}px: ${size.scrollWidth}`);
      const overflow = await page.evaluate(() => [...document.querySelectorAll("body *")]
        .filter(element => !element.closest(".opening, .reel") && element.getBoundingClientRect().right > window.innerWidth + 1)
        .map(element => element.className || element.tagName));
      assert.deepEqual(overflow, [], `${locale.lang} reaches past the right edge at ${viewport.width}px`);
      const backdrop = await page.locator(".hero-backdrop").boundingBox();
      assert.equal(backdrop.x, 0);
      assert.equal(backdrop.width, viewport.width, `${locale.lang} hero image leaves a gap at ${viewport.width}px`);
      await page.close();
    }

    const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
    await page.goto(locale.url);
    await page.evaluate(() => { document.documentElement.style.scrollBehavior = "auto"; });
    const install = page.locator("#install .install-methods");
    assert.equal(await install.evaluate(element => getComputedStyle(element).opacity), "0");
    await install.scrollIntoViewIfNeeded();
    await page.waitForFunction(() => getComputedStyle(document.querySelector("#install .install-methods")).opacity === "1");
    const guide = page.locator(".install .guide-link");
    const preview = page.locator(".install .guide-preview");
    const settled = () => page.waitForFunction(() => getComputedStyle(document.querySelector(".install .guide-preview")).transform === "none");
    const place = (top) => page.evaluate((y) => {
      const link = document.querySelector(".install .guide-link");
      window.scrollBy(0, link.getBoundingClientRect().top - y);
    }, top);
    await place(640);
    await guide.hover();
    await settled();
    assert.equal(await preview.evaluate(element => element.classList.contains("is-below")), false);
    const above = await preview.boundingBox();
    const link = await guide.boundingBox();
    assert.ok(above.y >= 56, `the preview sits under the header: ${above.y}`);
    assert.ok(above.x >= 0 && above.x + above.width <= 1280, `the preview stays in the viewport: ${above.x}+${above.width}`);
    assert.ok(above.y + above.height <= link.y);
    assert.ok(above.width >= 700, `the preview is large enough to read: ${above.width}`);
    await page.mouse.move(above.x + above.width / 2, above.y + above.height / 2);
    assert.equal(await preview.isVisible(), true);
    await page.mouse.move(2, 2);
    await place(100);
    await guide.hover();
    await settled();
    assert.equal(await preview.evaluate(element => element.classList.contains("is-below")), true);
    const below = await preview.boundingBox();
    const movedLink = await guide.boundingBox();
    assert.ok(below.y >= movedLink.y + movedLink.height);
    assert.ok(below.y + below.height <= 900);
    await page.close();

    const touch = await browser.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true, reducedMotion: "reduce" });
    const touchPage = await touch.newPage();
    await touchPage.goto(locale.url);
    const inline = await touchPage.locator(".install .guide-preview").boundingBox();
    assert.ok(inline && inline.x >= 0 && inline.x + inline.width <= 390, `the touch preview stays in the viewport: ${JSON.stringify(inline)}`);
    await touch.close();
  }

  const template = await readFile(new URL("index.html", import.meta.url), "utf8");
  const releases = {
    mac: {
      version: "v1.2.1-test.3", test: true,
      url: "https://github.com/example/test/releases/download/v1.2.1-test.3/preview.dmg",
      notes: "https://github.com/example/test/releases/tag/v1.2.1-test.3",
    },
    windows: {
      version: "v1.3.0", test: false,
      url: "https://github.com/example/official/releases/download/v1.3.0/installer.exe",
      notes: "https://github.com/example/official/releases/tag/v1.3.0",
    },
  };
  for (const [system, platform, architecture] of [["mac", "macOS", "arm"], ["windows", "Windows", "x86"]]) {
    const release = releases[system];
    const client = await browser.newPage({ locale: "zh-CN", reducedMotion: "reduce" });
    await client.addInitScript(({ platform, architecture }) => {
      Object.defineProperty(navigator, "userAgentData", {
        value: { platform, getHighEntropyValues: async () => ({ architecture, bitness: "64" }) },
      });
    }, { platform, architecture });
    for (const locale of locales) {
      await client.route(locale.url, route => route.fulfill({
        contentType: "text/html",
        body: renderDownloadPage(template, releases, locale.lang),
      }));
      await client.goto(locale.url);
      const recommended = client.locator(".hero .actions > a.primary");
      await recommended.waitFor({ state: "visible" });
      assert.equal(await recommended.getAttribute("href"), release.url);
      assert.equal(await client.locator(".scroll-actions .actions > a.primary").getAttribute("href"), release.url);
      assert.equal(await client.locator("#download").count(), 1);
      assert.equal(await client.locator(`.install .desktop-button[data-system="${system}"]`).getAttribute("href"), release.url);
      const badge = client.locator(".hero .eyebrow");
      assert.equal(await badge.getAttribute("href"), releases.windows.notes);
      assert.ok((await badge.innerText()).includes(releases.windows.version));
      const summary = await client.locator(".hero summary").evaluate(element => getComputedStyle(element));
      assert.equal(summary.backgroundImage, "none");
      assert.equal(summary.backgroundColor, "rgb(255, 90, 77)");
      await client.locator(".hero summary").click();
      for (const area of [".hero details", ".scroll-actions", ".method-desktop"]) {
        const help = client.locator(`${area} a[href$="#macos-first-launch"]`);
        assert.equal(await help.getAttribute("href"),
          `${repository}/blob/main/docs/guides/${locale.guide}#macos-first-launch`);
      }
      const detail = await client.locator(`.hero details [data-system="${system}"] small`).innerText();
      assert.ok(detail.includes(release.version));
      assert.equal(detail.includes(locale.testLabel), release.test);
      const note = client.getByRole("link", { name: `${platform} ${locale.notesLabel}`, exact: true });
      assert.equal(await note.getAttribute("href"), release.notes);
      await client.locator(".hero summary").press("Escape");
    }
    await client.close();
  }

  const testBuild = {
    version: "v1.4.0-test.1", test: true,
    url: "https://github.com/example/test/releases/download/v1.4.0-test.1/preview.exe",
    notes: "https://github.com/example/test/releases/tag/v1.4.0-test.1",
  };
  const badgeCases = [
    { installers: {}, latest: null },
    { installers: { mac: releases.mac, windows: testBuild }, latest: null },
    { installers: { mac: testBuild, windows: releases.windows }, latest: releases.windows },
  ];
  const empty = await browser.newPage({ reducedMotion: "reduce" });
  for (const { installers, latest } of badgeCases) {
    for (const locale of locales) {
      await empty.route(locale.url, route => route.fulfill({
        contentType: "text/html",
        body: renderDownloadPage(template, installers, locale.lang),
      }));
      await empty.goto(locale.url);
      if (latest) {
        assert.equal(await empty.locator(".hero .eyebrow").getAttribute("href"), latest.notes);
        assert.ok((await empty.locator(".hero .eyebrow").innerText()).includes(latest.version));
      } else {
        assert.equal(await empty.locator(".hero .eyebrow").isVisible(), false);
      }
      if (Object.keys(installers).length) continue;
      assert.equal(await empty.locator(".hero .actions > a.primary").getAttribute("href"), "#install-heading");
      assert.equal(await empty.locator(".install .desktop-button.is-unavailable").count(), 2);
      assert.equal(await empty.locator(".footer a[href*='/releases/']").count(), 0);
    }
  }
  await empty.close();
} finally {
  await browser.close();
}
