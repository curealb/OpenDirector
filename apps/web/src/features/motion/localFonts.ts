import { request } from "../../backend/api.ts";

export type LocalFontCategory = "cjk" | "serif" | "sans" | "mono" | "display";

export interface LocalSystemFont {
  family: string;
  category: LocalFontCategory;
}

const FALLBACK_LOCAL_FONTS: ReadonlyArray<LocalSystemFont> = [
  { family: "PingFang SC", category: "cjk" },
  { family: "Songti SC", category: "cjk" },
  { family: "Kaiti SC", category: "cjk" },
  { family: "Heiti SC", category: "cjk" },
  { family: "Hiragino Sans GB", category: "cjk" },
  { family: "Georgia", category: "serif" },
  { family: "Didot", category: "serif" },
  { family: "Baskerville", category: "serif" },
  { family: "Palatino", category: "serif" },
  { family: "Times New Roman", category: "serif" },
  { family: "Snell Roundhand", category: "display" },
  { family: "Futura", category: "sans" },
  { family: "Avenir Next", category: "sans" },
  { family: "Helvetica Neue", category: "sans" },
  { family: "Optima", category: "sans" },
  { family: "Menlo", category: "mono" },
  { family: "Monaco", category: "mono" },
  { family: "Courier New", category: "mono" },
];

let cachedFonts: LocalSystemFont[] | null = null;
let inflight: Promise<LocalSystemFont[]> | null = null;

export async function loadLocalSystemFonts(): Promise<LocalSystemFont[]> {
  if (cachedFonts) return cachedFonts;
  if (inflight) return inflight;
  inflight = request<{ fonts?: LocalSystemFont[] }>("/creation/fonts/local")
    .then((res) => {
      const list = Array.isArray(res?.fonts)
        ? res.fonts.filter(
            (item): item is LocalSystemFont =>
              Boolean(item && typeof item.family === "string" && item.family.trim()),
          )
        : [];
      cachedFonts = list.length > 0 ? list : [...FALLBACK_LOCAL_FONTS];
      return cachedFonts;
    })
    .catch(() => {
      cachedFonts = [...FALLBACK_LOCAL_FONTS];
      return cachedFonts;
    })
    .finally(() => {
      inflight = null;
    });
  return inflight;
}
