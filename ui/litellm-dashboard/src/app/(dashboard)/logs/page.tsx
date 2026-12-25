"use client";

import useAuthorized from "@/app/(dashboard)/hooks/useAuthorized";
import { useQuery } from "@tanstack/react-query";
import { getSpendLogsAccess, type SpendLogsAccess } from "@/components/networking";
import SpendLogsTable from "@/components/view_logs";
export const canAccessLogsPage = (logAccess: SpendLogsAccess | null | undefined): boolean =>
  logAccess?.can_view_logs === true;

export default function Logs() {
  const { accessToken, userRole, userId, token, isLoading: isAuthorizationLoading } = useAuthorized();
  const { data: logAccess, isLoading: isAccessLoading, isError: isAccessError } = useQuery({
    queryKey: ["spendLogsAccess", accessToken, userId],
    queryFn: () => getSpendLogsAccess(accessToken as string),
    enabled: !!accessToken && !!userId,
    retry: false,
  });

  if (isAuthorizationLoading || isAccessLoading) {
    return <div className="p-6 text-sm text-muted-foreground">正在检查日志权限…</div>;
  }

  if (isAccessError || !canAccessLogsPage(logAccess)) {
    return (
      <div className="flex min-h-[240px] items-center justify-center p-6">
        <div className="max-w-md rounded-lg border p-6 text-center">
          <h1 className="text-lg font-medium">无权访问日志</h1>
          <p className="mt-2 text-sm text-muted-foreground">当前账号未被授予日志页面权限。</p>
        </div>
      </div>
    );
  }

  return (
    <SpendLogsTable
      userID={userId}
      userRole={userRole}
      token={token}
      accessToken={accessToken}
      logAccess={logAccess}
    />
  );
}
