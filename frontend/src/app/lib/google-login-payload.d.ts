export function buildGoogleLoginPayload(
  idToken: string,
  challengeId: string,
  state: string,
): {
  id_token: string;
  challenge_id: string;
  state: string;
};
