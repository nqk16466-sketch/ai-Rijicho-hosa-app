import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// base: GitHub Pages（https://<ユーザー>.github.io/<リポジトリ>/）に置けるよう相対パスにする
export default defineConfig({
  plugins: [react()],
  base: "./",
  server: {
    // 開発中は /api への呼び出しを、パソコン内の API サーバーに転送する
    proxy: { "/api": "http://localhost:8000" },
  },
});
