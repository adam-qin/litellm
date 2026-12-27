import { describe, expect, it } from "vitest";
import { canAccessLogsPage } from "./page";
import { logAccessErrorMessage } from "../hooks/useSpendLogsAccess";

it("distinguishes expired sessions, denials and unavailable checks", () => {
  expect(logAccessErrorMessage({ status: 401 })).toContain("重新登录");
  expect(logAccessErrorMessage({ response: { status: 403 } })).toContain("无权");
  expect(logAccessErrorMessage({ status: 500 })).toContain("重试");
  expect(logAccessErrorMessage(new Error())).toContain("重试");
});

describe("canAccessLogsPage", () => {
  it("allows server-authorized own-log access", () => {
    expect(
      canAccessLogsPage({
        can_view_logs: true,
        can_view_own_logs: true,
        can_view_team_logs: false,
        is_global_admin: false,
        permitted_team_ids: [],
      }),
    ).toBe(true);
  });

  it("allows team and global access returned by the server", () => {
    expect(
      canAccessLogsPage({
        can_view_logs: true,
        can_view_own_logs: true,
        can_view_team_logs: true,
        is_global_admin: false,
        permitted_team_ids: ["team-a"],
      }),
    ).toBe(true);
    expect(
      canAccessLogsPage({
        can_view_logs: true,
        can_view_own_logs: true,
        can_view_team_logs: true,
        is_global_admin: true,
        permitted_team_ids: null,
      }),
    ).toBe(true);
  });

  it("fails closed for missing, denied, or malformed access", () => {
    expect(canAccessLogsPage(null)).toBe(false);
    expect(canAccessLogsPage(undefined)).toBe(false);
    expect(
      canAccessLogsPage({
        can_view_logs: false,
        can_view_own_logs: true,
        can_view_team_logs: false,
        is_global_admin: false,
        permitted_team_ids: [],
      }),
    ).toBe(false);
  });
});
