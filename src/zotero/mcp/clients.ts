/** Agent clients the settings page can produce a connection configuration for, by display name. */
export const MCP_CLIENT_NAMES = {
  codex: 'Codex',
  'claude-code': 'Claude Code',
  'claude-desktop': 'Claude Desktop',
  dsh: 'DeepSeek Harness',
} as const;

export type McpClient = keyof typeof MCP_CLIENT_NAMES;

const SERVER_NAME = 'zotero-vectorize';

/** The configuration that connects a client to this server, in the form that client takes. */
export function mcpClientConfig(client: McpClient, url: string, token: string): string {
  const auth = `Bearer ${token}`;
  switch (client) {
    case 'codex':
      return `[mcp_servers.zotero_vectorize]\nurl = "${url}"\nhttp_headers = { Authorization = "${auth}" }\n`;
    case 'claude-code':
      return `claude mcp add --transport http --scope user ${SERVER_NAME} ${url} --header "Authorization: ${auth}"\n`;
    case 'claude-desktop':
      // Claude Desktop starts local servers as commands, so mcp-remote bridges to the HTTP endpoint. The header
      // comes from an environment variable because some platforms split arguments that contain spaces.
      return JSON.stringify({ mcpServers: { [SERVER_NAME]: {
        command: 'npx',
        args: ['-y', 'mcp-remote', url, '--header', 'Authorization:${AUTH_HEADER}'],
        env: { AUTH_HEADER: auth },
      } } }, null, 2) + '\n';
    case 'dsh':
      return [
        `- id: mcp-${SERVER_NAME}`,
        "  name: '@deepseek-ai/dsh-mcp-client'",
        '  config:',
        `    serverName: ${SERVER_NAME}`,
        '    transport: streamable-http',
        `    url: ${url}`,
        '    headers:',
        `      Authorization: '${auth}'`,
        '',
      ].join('\n');
  }
}
