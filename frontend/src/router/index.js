import { createRouter, createWebHistory } from "vue-router";
import { session } from "../stores/session";

const routes = [
  { path: "/login", name: "login", component: () => import("../views/LoginView.vue"), meta: { public: true, title: "登录" } },
  { path: "/authorize", name: "authorize", component: () => import("../views/AuthorizeView.vue"), meta: { title: "助手授权" } },
  {
    path: "/",
    component: () => import("../layouts/AppShell.vue"),
    children: [
      { path: "", name: "dashboard", component: () => import("../views/DashboardView.vue"), meta: { title: "总览" } },
      { path: "transactions", name: "transactions", component: () => import("../views/TransactionsView.vue"), meta: { title: "账户流水" } },
      { path: "transfer", name: "transfer", component: () => import("../views/TransferView.vue"), meta: { title: "转账" } },
      { path: "payees", name: "payees", component: () => import("../views/PayeesView.vue"), meta: { title: "收款人" } },
      { path: "cards", name: "cards", component: () => import("../views/CardsView.vue"), meta: { title: "卡片与额度" } },
      { path: "funds", name: "funds", component: () => import("../views/FundsView.vue"), meta: { title: "代扣协议" } },
      { path: "pay", name: "pay", component: () => import("../views/PayView.vue"), meta: { title: "商户支付" } },
      { path: "wealth", name: "wealth", component: () => import("../views/WealthView.vue"), meta: { title: "理财" } },
      { path: "deposits", name: "deposits", component: () => import("../views/DepositsView.vue"), meta: { title: "定期存款" } },
      { path: "confirm/:id?", name: "confirm", component: () => import("../views/ConfirmCenterView.vue"), meta: { title: "确认中心" } },
      { path: "grants", name: "grants", component: () => import("../views/GrantsView.vue"), meta: { title: "助手授权" } },
      { path: "audit", name: "audit", component: () => import("../views/AuditView.vue"), meta: { title: "审计记录" } },
      ...(import.meta.env.DEV || import.meta.env.VITE_ENABLE_DEMO === "1"
        ? [{ path: "demo", name: "demo", component: () => import("../views/DemoView.vue"), meta: { title: "演示控制台" } }]
        : []),
    ],
  },
  { path: "/:pathMatch(.*)*", redirect: "/" },
];

const router = createRouter({
  history: createWebHistory(),
  routes,
  scrollBehavior: () => ({ top: 0 }),
});

router.beforeEach((to) => {
  if (!to.meta.public && !session.token) return { name: "login", query: { redirect: to.fullPath } };
  if (to.name === "login" && session.token) return { name: "dashboard" };
});

router.afterEach((to) => {
  document.title = `${to.meta.title || "澜台"} · 澜台`;
});

export default router;
