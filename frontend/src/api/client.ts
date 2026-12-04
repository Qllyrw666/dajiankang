/**
 * axios 实例与错误归一化。
 *
 * 后端错误契约严格三字段 code / message / request_id，5xx 只给通用文案；
 * 前端不做二次解释，只补齐「网络不可达」「超时」这两类 axios 层错误。
 */
import axios, { AxiosError } from 'axios'

import type { ApiErrorCode, ErrorResponse } from './types'

export const API_BASE = import.meta.env.VITE_API_BASE ?? '/api/v1'

export const USE_MOCK = import.meta.env.VITE_USE_MOCK === 'true'

export class ApiError extends Error {
  code: ApiErrorCode
  requestId: string
  httpStatus?: number
  retryAfter?: number

  constructor(
    code: ApiErrorCode,
    message: string,
    requestId = '',
    httpStatus?: number,
    retryAfter?: number,
  ) {
    super(message)
    this.name = 'ApiError'
    this.code = code
    this.requestId = requestId
    this.httpStatus = httpStatus
    this.retryAfter = retryAfter
  }
}

export const http = axios.create({
  baseURL: API_BASE,
  // 后端 ask_timeout 默认 30s（interfaces/dependencies.py）；前端留 5s 余量，
  // 不设 60s——否则服务端早已返回 504，用户还要多等 25 秒。
  timeout: 35_000,
  headers: { 'Content-Type': 'application/json' },
})

function isErrorResponse(value: unknown): value is ErrorResponse {
  if (typeof value !== 'object' || value === null) return false
  const body = value as Record<string, unknown>
  return typeof body.code === 'string' && typeof body.message === 'string'
}

export function toApiError(error: unknown): ApiError {
  if (error instanceof ApiError) return error

  // 用户主动停止：是正常交互，不是错误
  if (axios.isCancel(error)) {
    return new ApiError('CANCELED', '已停止本次请求。')
  }

  if (axios.isAxiosError(error)) {
    const axiosError = error as AxiosError
    const status = axiosError.response?.status
    const body = axiosError.response?.data

    if (isErrorResponse(body)) {
      const retryAfterRaw = axiosError.response?.headers?.['retry-after']
      const retryAfter =
        retryAfterRaw === undefined ? undefined : Number.parseInt(String(retryAfterRaw), 10)
      return new ApiError(
        body.code,
        body.message,
        body.request_id,
        status,
        Number.isFinite(retryAfter as number) ? (retryAfter as number) : undefined,
      )
    }

    if (axiosError.code === 'ECONNABORTED' || axiosError.code === 'ETIMEDOUT') {
      return new ApiError('GATEWAY_TIMEOUT', '请求处理超时，请稍后重试。')
    }

    if (!axiosError.response) {
      return new ApiError(
        'NETWORK_ERROR',
        '无法连接问答服务，请确认后端已启动（127.0.0.1:8000）或稍后重试。',
      )
    }

    return new ApiError(
      status && status >= 500 ? 'INTERNAL_ERROR' : 'INVALID_REQUEST',
      '请求未能完成，请稍后重试。',
      '',
      status,
    )
  }

  return new ApiError('INTERNAL_ERROR', '发生未知错误，请稍后重试。')
}
