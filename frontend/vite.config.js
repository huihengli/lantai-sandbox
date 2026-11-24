import { defineConfig, loadEnv } from "vite";
import vue from "@vitejs/plugin-vue";

// 开发时把后端三个前缀代理到澜台后端，避免跨域。
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const target = env.VITE_API_TARGET || "http://localhost:8001";
  const proxy = Object.fromEntries(["/api", "/ui", "/admin", "/healthz"].map((p) => [p, { target, changeOrigin: true }]));
  // 与后端托管时一致：禁止被其他页面嵌入，防止授权页、确认中心被诱导点击
  const headers = { "X-Frame-Options": "DENY", "Content-Security-Policy": "frame-ancestors 'none'" };
  return { plugins: [vue()], server: { port: 5172, proxy, headers } };
});
