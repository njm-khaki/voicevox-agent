// OpenAPI から生成した schema.d.ts を使う型付きクライアント (要件: クライアントはOpenAPI参照でコード生成)
import createClient from "openapi-fetch";
import type { paths } from "./schema";
export const api = createClient<paths>({ baseUrl: "" }); // nginx が /api を APIサーバーへ中継
