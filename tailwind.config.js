/** Tailwind build settings. Colours are CSS variables (web/static/src/input.css), so light and dark themes switch by
 *  changing the variables, not by writing dark: variants everywhere. Rebuild:
 *    tools/tailwindcss.exe -c tailwind.config.js -i web/static/src/input.css -o web/static/tailwind.css --minify */
module.exports = {
  content: ["./web/templates/**/*.html", "./web/static/app.js"],
  theme: {
    extend: {
      fontFamily: { sans: ["Inter", "-apple-system", "SF Pro Text", "PingFang SC", "Microsoft YaHei", "system-ui", "sans-serif"] },
      colors: {
        canvas: "var(--canvas)", surface: "var(--surface)", raised: "var(--raised)", ink: "var(--ink)", soft: "var(--soft)",
        mute: "var(--mute)", line: "var(--line)", hero: "var(--hero)", "hero-ink": "var(--hero-ink)", nav: "var(--nav)",
        teal: { DEFAULT: "var(--teal)", ink: "var(--teal-ink)", bg: "var(--teal-bg)" },
        coral: { DEFAULT: "var(--coral)", ink: "var(--coral-ink)", bg: "var(--coral-bg)" },
        amber: { ink: "var(--amber-ink)", bg: "var(--amber-bg)" },
      },
    },
  },
  plugins: [],
};
