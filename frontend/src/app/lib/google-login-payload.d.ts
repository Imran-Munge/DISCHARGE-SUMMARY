export function buildGoogleLoginPayload(
  idToken: string,
  challengeId: string,
  state: string,
  invitationCode?: string,
): {
  id_token: string;
  challenge_id: string;
  state: string;
  invitation_code?: string;
};
