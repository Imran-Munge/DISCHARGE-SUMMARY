export function buildGoogleLoginPayload(
  idToken: string,
  challengeId: string,
  state: string,
  invitationCode?: string,
  bootstrapToken?: string,
): {
  id_token: string;
  challenge_id: string;
  state: string;
  invitation_code?: string;
  platform_admin_bootstrap_token?: string;
};
