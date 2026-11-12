export const ADMIN_SIGN_IN_HREF = "/login?next=%2Fplatform";

export function postLoginDestination(next, isPlatformAdmin) {
  const safeDestination = typeof next === "string" && /^\/(platform|hospital)(\/|$|\?|#)/.test(next) ? next : "/";
  return safeDestination === "/platform" && !isPlatformAdmin ? "/" : safeDestination;
}
