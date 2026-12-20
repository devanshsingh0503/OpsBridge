import { getNeonAuth } from "@/lib/auth/server";

type RouteContext = { params: Promise<{ path: string[] }> };

export async function GET(request: Request, ctx: RouteContext): Promise<Response> {
  return getNeonAuth().handler().GET(request, ctx);
}

export async function POST(request: Request, ctx: RouteContext): Promise<Response> {
  return getNeonAuth().handler().POST(request, ctx);
}

export async function PUT(request: Request, ctx: RouteContext): Promise<Response> {
  return getNeonAuth().handler().PUT(request, ctx);
}

export async function DELETE(request: Request, ctx: RouteContext): Promise<Response> {
  return getNeonAuth().handler().DELETE(request, ctx);
}

export async function PATCH(request: Request, ctx: RouteContext): Promise<Response> {
  return getNeonAuth().handler().PATCH(request, ctx);
}
