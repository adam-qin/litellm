import { describe, expect, it } from "vitest";
import { canAccessLogsPage } from "./page";

describe("canAccessLogsPage", () => {
  it("allows proxy admins without internal page settings", () => {
    expect(canAccessLogsPage("Admin", null)).toBe(true);
    expect(canAccessLogsPage("Admin Viewer", undefined)).toBe(true);
    expect(canAccessLogsPage("proxy_admin_viewer", [])).toBe(true);
  });

  it("requires logs page visibility for internal users", () => {
    expect(canAccessLogsPage("Internal User", ["logs"])).toBe(true);
    expect(canAccessLogsPage("Internal Viewer", ["usage"])).toBe(false);
    expect(canAccessLogsPage("Internal User", undefined)).toBe(false);
  });

  it("fails closed for missing or unrelated roles", () => {
    expect(canAccessLogsPage(null, ["logs"])).toBe(false);
    expect(canAccessLogsPage("Org Admin", ["logs"])).toBe(false);
    expect(canAccessLogsPage("Unknown Role", ["logs"])).toBe(false);
  });
});
