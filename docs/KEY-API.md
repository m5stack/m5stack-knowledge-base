# 通过 API 签发指定权限的密钥

管理员用带 `admin.write` 的 Bearer 密钥调用 `POST /api/v1/admin/keys`。下面给一个 Agent 签发独立密钥，它只能检索 `products-docs` 并按修订回读正文，不能下载原件、写入文档或管理知识库。**只把新签发的读者密钥交给 Agent**，管理员密钥留在签发端。

## 网页模板与 API 字段

在「管理」→「创建密钥」填好名称并选好权限，点「API 预览」→「复制 JSON」。预览直接生成当前表单的请求体，不会发送签发请求，也不包含管理员密钥。可用它替换下方示例的 `--json` 参数内容。

请求里直接填写 `scopes` 和对应的集合数组。以下模板不授予写入和管理权限。不同操作可以指定不同的集合。

| 网页模板 | `scopes` | 需要填写的集合数组 |
|---|---|---|
| 检索与正文 | `["search","text.read"]` | `search_collections`、`text_collections` |
| 完整只读 | `["files.read","search","text.read"]` | `files_collections`、`search_collections`、`text_collections` |
| 仅检索 | `["search"]` | `search_collections` |
| 仅原件 | `["files.read"]` | `files_collections` |

有 `admin.read` 时可用 `GET /api/v1/admin/collections` 分页核对集合标识。内部索引 `pdf-extractions` 不可授权，请使用相应的原件集合。只有 `admin.write` 时可以直接填写已知的集合标识。请将 `admin.write` 留给管理员，该权限也能签发其他管理员密钥。

## 签发并核对权限

在管理员的 Bash 环境中使用 curl 8.3+ 和 jq。提前准备下列变量，密钥文件放在仓库外的私有目录。

| 变量 | 内容 |
|---|---|
| `BASE_URL` | 受信的 HTTPS 服务根地址，不含 `/api/v1`。使用私有 CA 时另设 `KB_CA_FILE` 指向核验过的 PEM 文件 |
| `KB_ADMIN_TOKEN_FILE` | 已有、仅管理员可读的单行密钥文件路径 |
| `KB_AGENT_TOKEN_FILE` | 保存读者密钥的新文件路径，须尚不存在 |
| `KB_KEY_OPERATION_ID` | 为本次签发生成并保存的唯一请求标识，例如 UUID。可用 1–128 个英文字母、数字或 `._:-`，查询回执时沿用该值 |

以下函数由 curl 直接读文件，在进程内构造请求头。不要启用请求跟踪、打印完整响应或记录认证头。

```bash
api=${BASE_URL:?}
api="${api%/}/api/v1"
kb_request() {
  local token_file=${1:?}
  shift
  local ca=()
  if [[ -n ${KB_CA_FILE:-} ]]; then
    ca=(--cacert "$KB_CA_FILE")
  fi
  curl -q -fsS --proto '=https' "${ca[@]}" \
    --variable "token@$token_file" --expand-header 'Authorization: Bearer {{token:trim}}' "$@"
}

(
  set -eC -o pipefail
  umask 077
  {
    kb_request "${KB_ADMIN_TOKEN_FILE:?}" "$api/admin/keys" \
      -H "Idempotency-Key: ${KB_KEY_OPERATION_ID:?}" \
      --json '{
        "name": "product-reader",
        "scopes": ["search", "text.read"],
        "search_collections": ["products-docs"],
        "text_collections": ["products-docs"]
      }' | jq -er '.token | select(type == "string" and startswith("kb_"))'
  } > "${KB_AGENT_TOKEN_FILE:?}"
  kb_request "$KB_AGENT_TOKEN_FILE" "$api/me" |
    jq '{id, name, scopes, search_collections, text_collections, files_collections, write_collections}'
)
```

首次成功返回 HTTP 201，响应中的 `token` **只返回一次**。脚本将它写入仅本人可读的新文件，拒绝覆盖已有文件。终端只显示新身份的授权摘要。核对 `id` 和范围后，通过凭据管理器交付，Agent 按[接入指南](AGENT-SETUP.md)设置自己的 `KB_TOKEN_FILE`。

`name` 用来区分使用者。`scopes` 决定操作，`search_collections` 和 `text_collections` 分别限定可检索和可回读的集合。省略的授权范围默认为空。若只要检索片段，删去 `text.read` 和 `text_collections`。可添加 `expires_at` 指定带时区的未来失效时间，省略时不自动过期。其他授权组合见[权限表](ACCESS-AND-FILES.md#2-请求与授权)。

此例查询时省略集合也只会搜索 `products-docs`。显式搜索其他集合、下载原件、写入或管理返回 `403`。按文档标识回读未授权集合的正文返回 `404`。

## 回执、重试与撤销

若超时、收到 `503 write_outcome_unknown` 或保存失败，先用原签发身份和同一标识查回执。空文件不能作为密钥使用。

```bash
kb_request "$KB_ADMIN_TOKEN_FILE" "$api/admin/key-operation" \
  -H "Idempotency-Key: ${KB_KEY_OPERATION_ID:?}" | jq -e '{status, id}'
```

- `200` 且 `status=committed` 表示已签发。同一身份、标识和参数重发创建请求也只返回 `status`、`id`，不再返回明文，示例中的 jq 因取不到密钥而失败。变更参数后沿用标识会收到 `409`。
- `404` 表示暂未查到提交，原请求可能仍在执行。核对签发身份和标识，稍后再查。
- 已签发但丢失明文时，先撤销回执对应的密钥，再用新的请求标识和新的输出路径签发。回执只说明曾经提交，当前有效性用 `GET /api/v1/me` 核对。

仅在需要停用时，将 `KEY_ID` 设为核对过的读者密钥 `id`，由管理员执行下列请求。撤销后该密钥及关联会话立即失效，继续携带它调用 `/api/v1/me` 会收到 `401`。

```bash
kb_request "$KB_ADMIN_TOKEN_FILE" "$api/admin/keys/${KEY_ID:?}/revoke" \
  --data '' | jq -e '{status, id}'
```
