const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const loginPage = fs.readFileSync(
  path.join(__dirname, "../src/app/login/page.tsx"),
  "utf8",
);
const styles = fs.readFileSync(
  path.join(__dirname, "../src/app/globals.css"),
  "utf8",
);

const adminBranch = loginPage.match(
  /\{choice === "admin" \? \(([\s\S]*?)\) : \(/,
)?.[1];
const userFormStart = loginPage.indexOf('<form className="auth-form ds-user-form"');
const userFormEnd = loginPage.indexOf("</form>", userFormStart);
const userBranch = userFormStart >= 0 && userFormEnd >= 0
  ? loginPage.slice(userFormStart, userFormEnd + "</form>".length)
  : null;

test("Admin login renders only the Google sign-in option", () => {
  assert.ok(adminBranch, "Admin conditional branch should exist");
  assert.match(adminBranch, /ds-google-button/);
  assert.match(adminBranch, /Google sign-in is not configured/);
  assert.doesNotMatch(adminBranch, /ds-user-form|autoComplete="username"|type="password"/);
});

test("Google sign-in control is centered and constrained consistently at every viewport", () => {
  const sharedGoogleRule = styles.match(/\.auth-google\{([^}]*)\}/)?.[1];
  const ruleStart = styles.lastIndexOf(".ds-google-button {");
  const ruleEnd = styles.indexOf("}", ruleStart);
  const googleButtonRule = styles.slice(ruleStart, ruleEnd);
  assert.match(sharedGoogleRule, /display:flex/);
  assert.match(sharedGoogleRule, /align-items:center/);
  assert.match(sharedGoogleRule, /justify-content:center/);
  assert.match(googleButtonRule, /max-width:\s*400px/);
  assert.match(googleButtonRule, /margin-inline:\s*auto/);
});

test("User login renders username and password credentials", () => {
  assert.ok(userBranch, "User form should exist");
  assert.match(userBranch, /className="auth-form ds-user-form"/);
  assert.match(userBranch, /autoComplete="username"/);
  assert.match(userBranch, /autoComplete="current-password"/);
  assert.match(userBranch, /type=\{showPassword \? "text" : "password"\}/);
});

test("User Login is first in the role tabs and selected by default", () => {
  const userTab = loginPage.indexOf('aria-selected={choice === "user"}');
  const adminTab = loginPage.indexOf('aria-selected={choice === "admin"}');
  assert.ok(userTab >= 0 && adminTab > userTab, "User tab should precede Admin tab in document order");
  assert.match(loginPage, /useState<"admin" \| "user">\("user"\)/);
  assert.match(loginPage, /useRef<"admin" \| "user">\("user"\)/);
});

test("switching roles clears credentials and transient login state", () => {
  const switchRole = loginPage.match(
    /function switchRole\(nextChoice: "admin" \| "user"\) \{([\s\S]*?)\n  \}/,
  )?.[1];
  assert.ok(switchRole, "switchRole handler should exist");
  for (const reset of [
    "authAttemptRef.current += 1",
    "choiceRef.current = nextChoice",
    "setBusy(false)",
    'setUsername("")',
    'setPassword("")',
    "setShowPassword(false)",
    "setAgreeTerms(false)",
    'setNotice("")',
  ]) {
    assert.ok(switchRole.includes(reset), `Missing role-switch reset: ${reset}`);
  }
});

test("late Google script errors cannot leak into the User login state", () => {
  assert.match(
    loginPage,
    /if \(choiceRef\.current === "admin"\) setNotice\("Google sign-in could not load\."\)/,
  );
});

test("legal agreement checkbox keeps compact dimensions", () => {
  const checkboxRule = styles.match(
    /\.ds-field\.legal-agreement input\[type="checkbox"\] \{([\s\S]*?)\}/,
  )?.[1];
  assert.ok(checkboxRule, "Dedicated legal checkbox rule should exist");
  assert.match(checkboxRule, /width:\s*14px/);
  assert.match(checkboxRule, /height:\s*14px/);
  assert.match(checkboxRule, /padding:\s*0/);
});

test("login layout includes desktop, tablet, mobile, and short-viewport rules", () => {
  assert.match(styles, /overflow-x:\s*clip/);
  assert.match(styles, /@media \(max-width: 980px\)/);
  assert.match(styles, /@media \(max-width: 600px\)/);
  assert.match(styles, /@media \(max-width: 360px\)/);
  assert.match(styles, /@media \(max-height: 800px\) and \(min-width: 761px\)/);
  assert.match(styles, /background-size:\s*cover/);
  assert.match(styles, /url\('\/hospital-login-photo\.webp'\)/);
});

test("login navigation uses Next routing and the Google effect has complete dependencies", () => {
  assert.match(loginPage, /router\.replace\("\/admin"\)/);
  assert.match(loginPage, /router\.replace\("\/dashboard"\)/);
  assert.match(loginPage, /\}, \[choice, googleReady, initializeGoogleSignIn\]\);/);
  assert.doesNotMatch(loginPage, /window\.location\.assign/);
  assert.doesNotMatch(loginPage, /eslint-disable react-hooks\/set-state-in-effect/);
});
