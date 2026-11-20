// S1.3b: what each sign-in outcome means for the person signing in (codes come from /api/auth/callback).

export const REASONS: Record<string, string> = {
  signed_out: "You signed out.",
  expired: "Your session ended. Sign in again to continue.",
  no_access: "You signed in, but this account has no access to this workspace. Ask an administrator for an invitation.",
  user_disabled: "This account is disabled. Contact an administrator.",
  not_bootstrapped: "This deployment is not set up yet: an operator must create its workspace first.",
  reauth_failed: "Your identity provider did not confirm a fresh sign-in. Try again.",
  reauth_not_fresh: "Your identity provider did not ask you to sign in again, so the sign-in could not be confirmed. Try again.",
  invalid_id_token: "The identity provider's response could not be verified. Try again or contact an administrator.",
  login_expired: "The sign-in took too long. Start again.",
  login_not_found: "That sign-in link was already used or is unknown. Start again.",
  login_not_bound: "The sign-in did not start in this browser. Start again here.",
  state_mismatch: "The sign-in could not be matched to this browser. Start again.",
  provider_error: "The identity provider reported an error. Try again.",
  provider_unavailable: "The identity provider is unreachable. Try again later.",
};

export function reasonText(code: string | null): string | null {
  if (!code) return null;
  return REASONS[code] ?? "Sign-in did not complete. Try again.";
}
