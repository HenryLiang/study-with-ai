export const TERMINAL_RUN_STATUSES = new Set(['committed', 'failed', 'cancelled', 'superseded']);

export function runStatusLabel(status: string): string {
  switch (status) {
    case 'received':
      return '已接收，排队中';
    case 'running':
      return '正在处理';
    case 'committed':
      return '已完成并提交';
    case 'failed':
      return '处理失败';
    case 'cancelled':
      return '已取消';
    case 'superseded':
      return '已被更新的操作取代';
    default:
      return status || '未知状态';
  }
}

export function progressStateLabel(state: string): string {
  switch (state) {
    case 'independent':
      return '独立表现';
    case 'assisted':
      return '辅导后表现';
    case 'partial':
      return '部分达到';
    case 'review':
      return '待复核';
    case 'pending':
      return '待核';
    default:
      return state || '暂无记录';
  }
}

export function purposeLabel(purpose: string): string {
  switch (purpose) {
    case 'initial':
      return '初次检验';
    case 'recheck':
      return '复核题';
    case 'followup':
      return '巩固练习';
    case 'teach':
      return '概念讲解';
    default:
      return purpose || '学习活动';
  }
}

export function taskKindLabel(kind: string): string {
  switch (kind) {
    case 'assessment':
      return 'K1 检验题';
    case 'teach':
      return '公开讲解';
    default:
      return kind || '学习活动';
  }
}

export function helpKindLabel(kind: string): string {
  switch (kind) {
    case 'hint':
      return '提示';
    case 'example':
      return '示例参照';
    case 'review':
      return '概念回顾';
    case 'ask':
      return '答疑';
    default:
      return kind;
  }
}

export function helpStateLabel(state: string): string {
  switch (state) {
    case 'none':
      return '本题暂无已记录帮助';
    case 'hint':
      return '已使用提示';
    case 'example':
      return '已查看示例';
    case 'review':
      return '已查看回顾';
    case 'ask':
      return '已记录答疑帮助';
    case 'mixed':
      return '已使用多种帮助';
    case 'external':
      return '已声明外部帮助';
    case 'unknown':
      return '帮助展示状态待确认';
    default:
      return state;
  }
}

export function helpDeliveryLabel(status: string): string {
  switch (status) {
    case 'delivered':
      return '已交付';
    case 'unknown':
      return '是否展示待确认';
    default:
      return status;
  }
}

export function directionLabel(direction: string): string {
  if (direction === 'up') return '增大';
  if (direction === 'down') return '减小';
  return direction;
}

export function errorMessage(code: string, status: number): string {
  switch (code) {
    case 'unauthenticated':
      return '身份 token 无效或已失效（401），请重新输入本机身份 token。';
    case 'not_found':
      return '目标或记录不存在，或不属于当前身份（404）。';
    case 'revision_conflict':
      return '目标学习版本已变化（409），已重新读取快照，未自动重发。';
    case 'task_version_conflict':
      return '任务版本已变化（409），已重新读取快照并保留本地文本。';
    case 'task_not_current':
      return '当前活动已切换到其他任务（409），旧任务文本不会自动投到新题。';
    case 'draft_revision_conflict':
      return '草稿版本冲突（409）：服务端草稿已被其他操作更新，下方保留两份文本供对照。';
    case 'goal_not_active':
      return '当前目标不是进行中状态（例如已暂停），请先继续学习后再提交或求助（409）。';
    case 'task_not_assessable':
      return '当前活动不是可交卷的检验题（409）。';
    case 'run_not_retryable':
      return '该失败运行已不可重试或已有新的学习进展（409），已重新读取快照。';
    case 'retry_already_scheduled':
      return '已有该运行的重试在处理中（409），无需重复重试。';
    case 'event_id_conflict':
      return '幂等事件编号与原请求内容不一致（409），已停止自动重试。';
    case 'invalid_request':
    case 'invalid_event':
      return `请求内容不符合接口约束（422，${code}）。`;
    case 'service_unavailable':
      return '学习服务暂不可用或未配置数据库连接（503）。';
    case 'kimi_flash_unavailable':
      return 'Kimi Flash 在线目标当前未开放或不可用（503）。';
    case 'network_unreachable':
      return '网络连接失败或无网络，请求是否已到达服务端未确认。';
    case 'request_timeout':
      return '请求超时，服务端是否已处理该请求未确认。';
    default:
      return status ? `请求未完成（HTTP ${status}，${code || '未知错误'}）。` : `操作未完成（${code}）。`;
  }
}
