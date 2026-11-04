export function buildGoogleLoginPayload(idToken, challengeId, state, invitationCode) {
  return {
    id_token: idToken,
    challenge_id: challengeId,
    state,
    ...(invitationCode ? { invitation_code: invitationCode } : {}),
  };
}
