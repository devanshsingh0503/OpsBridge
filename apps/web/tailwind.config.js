/** @type {import('tailwindcss').Config} */
module.exports = {
  content: ["./src/**/*.{js,ts,jsx,tsx,mdx}"],
  theme: {
    extend: {
      colors: {
        obsidian: "#0a0d12",
        surface: "#11161f",
        borderSubtle: "#1f2937",
      },
    },
  },
  plugins: [],
};
