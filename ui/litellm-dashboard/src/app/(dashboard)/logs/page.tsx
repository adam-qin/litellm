"use client";

import useAuthorized from "@/app/(dashboard)/hooks/useAuthorized";
import { useQuery } from "@tanstack/react-query";
import { getUISettings } from "@/components/networking";
import SpendLogsTable from "@/components/view_logs";
import { internalUserRoles } from "@/utils/roles";

const proxyAdminRoles = ["Admin", "Admin Viewer", "proxy_admin", "proxy_admin_viewer"];

const LOGS_PAGE = "logs";

export const canAccessLogsPage = (userRole: string | null, enabledPages: string[] | null | undefined): boolean => {
  if (!userRole) return false;
  if (proxyAdminRoles.includes(userRole)) return true;
  return internalUserRoles.includes(userRole) && enabledPages?.includes(LOGS_PAGE) === true;
};

export default function Logs() {
  const { accessToken, userRole, userId, token, isLoading: isAuthorizationLoading } = useAuthorized();
  const isAdmin = userRole != null && proxyAdminRoles.includes(userRole);
  const { data: uiSettings, isLoading: isSettingsLoading } = useQuery({
    queryKey: ["logsPageUISettings", accessToken],
    queryFn: () => getUISettings(accessToken as string),
    enabled: !!accessToken && !isAdmin,
    retry: false,
  });

  if (isAuthorizationLoading || (!isAdmin && isSettingsLoading)) {
    return <div className="p-6 text-sm text-muted-foreground">正在检查日志权限…</div>;
  }

  const enabledPages = uiSettings?.values?.enabled_ui_pages_internal_users;
  if (!canAccessLogsPage(userRole, enabledPages)) {
    return (
      <div className="flex min-h-[240px] items-center justify-center p-6">
        <div className="max-w-md rounded-lg border p-6 text-center">
          <h1 className="text-lg font-medium">无权访问日志</h1>
          <p className="mt-2 text-sm text-muted-foreground">当前账号未被授予日志页面权限。</p>
        </div>
      </div>
    );
  }

  return <SpendLogsTable userID={userId} userRole={userRole} token={token} accessToken={accessToken} />;
}
