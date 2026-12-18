import { buildAlertFingerprintPath } from "../useAlerts";

describe("buildAlertFingerprintPath", () => {
  it("keeps slashes in the fingerprint as real path segments", () => {
    // Gateways with path normalization (e.g. Envoy Gateway's default
    // escapedSlashesAction=UnescapeAndRedirect) answer an encoded "%2F"
    // with a redirect that carries no CORS headers, while the backend
    // {fingerprint:path} routes accept the plain slashes.
    expect(buildAlertFingerprintPath("tz3/ns/app/svc", "/audit")).toBe(
      "/alerts/tz3/ns/app/svc/audit"
    );
  });

  it("percent-encodes query and fragment characters", () => {
    expect(buildAlertFingerprintPath("weird?a=b#c", "/audit")).toBe(
      "/alerts/weird%3Fa%3Db%23c/audit"
    );
  });

  it("percent-encodes spaces", () => {
    expect(buildAlertFingerprintPath("a b", "/audit")).toBe(
      "/alerts/a%20b/audit"
    );
  });

  it("double-encodes an encoded slash inside the fingerprint", () => {
    // A literal "%2F" in the fingerprint must not turn into a path
    // separator, so its "%" is encoded too.
    expect(buildAlertFingerprintPath("a%2Fb", "/audit")).toBe(
      "/alerts/a%252Fb/audit"
    );
  });

  it("keeps the query string after the fingerprint segments", () => {
    const url = `${buildAlertFingerprintPath(
      "tz3/ns/app/svc",
      "/audit"
    )}?groups=transitions&limit=500`;
    expect(url).toBe("/alerts/tz3/ns/app/svc/audit?groups=transitions&limit=500");
    // The query separator must stay a real "?" and not become part of the
    // fingerprint.
    expect(url).toContain("/audit?");
  });

  it("appends path suffixes verbatim", () => {
    expect(
      buildAlertFingerprintPath(
        "tz3/ns/app/svc",
        "/assign/2026-01-01T00:00:00Z"
      )
    ).toBe("/alerts/tz3/ns/app/svc/assign/2026-01-01T00:00:00Z");
  });
});
