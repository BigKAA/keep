import { buildAlertFingerprintPath } from "../useAlerts";

describe("buildAlertFingerprintPath", () => {
  it("percent-encodes slashes in the fingerprint", () => {
    expect(buildAlertFingerprintPath("ns/app/svc", "/audit")).toBe(
      "/alerts/ns%2Fapp%2Fsvc/audit"
    );
  });

  it("percent-encodes query and fragment characters", () => {
    expect(buildAlertFingerprintPath("weird?a=b#c", "/audit")).toBe(
      "/alerts/weird%3Fa%3Db%23c/audit"
    );
  });

  it("keeps the query string after the encoded fingerprint", () => {
    const url = `${buildAlertFingerprintPath(
      "ns/app/svc",
      "/audit"
    )}?groups=transitions&limit=500`;
    expect(url).toBe("/alerts/ns%2Fapp%2Fsvc/audit?groups=transitions&limit=500");
    // The query separator must stay a real "?" and not become part of the
    // fingerprint.
    expect(url).toContain("/audit?");
  });

  it("appends path suffixes verbatim", () => {
    expect(
      buildAlertFingerprintPath("ns/app/svc", "/assign/2026-01-01T00:00:00Z")
    ).toBe("/alerts/ns%2Fapp%2Fsvc/assign/2026-01-01T00:00:00Z");
  });
});
