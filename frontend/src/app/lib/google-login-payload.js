export function buildGoogleLoginPayload(idToken, challengeId, state, invitationCode, bootstrapToken) {
  return {
    id_token: idToken,
    challenge_id: challengeId,
    state,
    ...(invitationCode ? { invitation_code: invitationCode } : {}),
    ...(bootstrapToken ? { platform_admin_bootstrap_token: bootstrapToken } : {}),
  };
}
