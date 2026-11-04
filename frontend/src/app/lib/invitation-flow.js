export function invitationActivationUrl(origin, email) {
  const query = new URLSearchParams({ email }).toString();
  return `${origin}/activate?${query}`;
}

export function invitationShareMessage(url, code) {
  return `Open ${url} and activate using invitation code ${code}.`;
}

export function invitationCreatePayload(email, role) {
  return { email: email.trim(), role };
}

export function invitationAcceptPayload(email, code, password) {
  const payload = { email: email.trim(), pin: code };
  if (password) payload.password = password;
  return payload;
}

export function organizationOnboardingPayload(email, code, organizationName) {
  return { email: email.trim(), pin: code, organization_name: organizationName.trim() };
}
