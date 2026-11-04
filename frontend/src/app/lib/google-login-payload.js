export function buildGoogleLoginPayload(idToken, challengeId, state) {
  return { id_token: idToken, challenge_id: challengeId, state };
}
