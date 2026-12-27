import { useQuery } from "@tanstack/react-query";
import { getSpendLogsAccess } from "@/components/networking";

export function useSpendLogsAccess(accessToken?: string | null, userId?: string | null, enabled = true) {
  return useQuery({
    queryKey: ["spendLogsAccess", accessToken, userId],
    queryFn: () => getSpendLogsAccess(accessToken as string),
    enabled: enabled && !!accessToken && !!userId,
    retry: false,
  });
}

export function logAccessErrorMessage(error: unknown): string {
  const e = error as { status?: number; response?: { status?: number } } | null;
  const status = e?.response?.status ?? e?.status;
  if (status === 401) return "登录已失效，请重新登录。";
  if (status === 403) return "无权访问日志";
  return "暂时无法检查日志权限，请稍后重试。";
}
