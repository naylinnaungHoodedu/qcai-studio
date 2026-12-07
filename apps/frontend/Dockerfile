FROM node:24-alpine@sha256:da569d43a16b0fb87cfd57abdbf55e8bf7175a19683ebca4328bbddb68061a4c AS deps

WORKDIR /app

COPY package*.json ./
RUN npm ci


FROM node:24-alpine@sha256:da569d43a16b0fb87cfd57abdbf55e8bf7175a19683ebca4328bbddb68061a4c AS builder

WORKDIR /app

ARG API_BASE_URL=http://127.0.0.1:8000
ARG NEXT_PUBLIC_API_BASE_URL=http://127.0.0.1:8000
ARG ENABLE_DEMO_AUTH=true
ARG NEXT_PUBLIC_ENABLE_DEMO_AUTH=true
ARG NEXT_PUBLIC_COOKIE_DOMAIN=
ARG NEXT_PUBLIC_SITE_URL=https://qantumlearn.academy

ENV NEXT_TELEMETRY_DISABLED=1
ENV API_BASE_URL=$API_BASE_URL
ENV NEXT_PUBLIC_API_BASE_URL=$NEXT_PUBLIC_API_BASE_URL
ENV ENABLE_DEMO_AUTH=$ENABLE_DEMO_AUTH
ENV NEXT_PUBLIC_ENABLE_DEMO_AUTH=$NEXT_PUBLIC_ENABLE_DEMO_AUTH
ENV NEXT_PUBLIC_COOKIE_DOMAIN=$NEXT_PUBLIC_COOKIE_DOMAIN
ENV NEXT_PUBLIC_SITE_URL=$NEXT_PUBLIC_SITE_URL

COPY --from=deps /app/node_modules ./node_modules
COPY . .

# Phase 11 (web quality): the build id each web-vitals sample carries (design E6a). Next.js inlines NEXT_PUBLIC_* values
# when it builds, so the id is set in this stage, before `npm run build`; Cloud Build passes GIT_SHA.
ARG GIT_SHA=unknown
ENV NEXT_PUBLIC_BUILD_SHA=$GIT_SHA

RUN npm run build


FROM node:24-alpine@sha256:da569d43a16b0fb87cfd57abdbf55e8bf7175a19683ebca4328bbddb68061a4c AS runner

WORKDIR /app

ARG API_BASE_URL=http://127.0.0.1:8000
ARG NEXT_PUBLIC_API_BASE_URL=http://127.0.0.1:8000
ARG ENABLE_DEMO_AUTH=true
ARG NEXT_PUBLIC_ENABLE_DEMO_AUTH=true
ARG NEXT_PUBLIC_COOKIE_DOMAIN=
ARG NEXT_PUBLIC_SITE_URL=https://qantumlearn.academy

ENV NODE_ENV=production
ENV NEXT_TELEMETRY_DISABLED=1
ENV HOSTNAME=0.0.0.0
ENV PORT=3000
ENV API_BASE_URL=$API_BASE_URL
ENV NEXT_PUBLIC_API_BASE_URL=$NEXT_PUBLIC_API_BASE_URL
ENV ENABLE_DEMO_AUTH=$ENABLE_DEMO_AUTH
ENV NEXT_PUBLIC_ENABLE_DEMO_AUTH=$NEXT_PUBLIC_ENABLE_DEMO_AUTH
ENV NEXT_PUBLIC_COOKIE_DOMAIN=$NEXT_PUBLIC_COOKIE_DOMAIN
ENV NEXT_PUBLIC_SITE_URL=$NEXT_PUBLIC_SITE_URL
# The commit this image was built from, reported by /health (AC-1-7). Cloud Build passes it.
ARG GIT_SHA=unknown
ENV GIT_SHA=$GIT_SHA

RUN addgroup -S qcai && adduser -S qcai -G qcai

COPY --from=builder /app/public ./public
COPY --from=builder --chown=qcai:qcai /app/.next/standalone ./
COPY --from=builder --chown=qcai:qcai /app/.next/static ./.next/static

USER qcai

EXPOSE 3000

CMD ["node", "server.js"]
