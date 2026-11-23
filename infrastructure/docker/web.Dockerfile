FROM node:24.16.0-bookworm-slim@sha256:2c87ef9bd3c6a3bd4b472b4bec2ce9d16354b0c574f736c476489d09f560a203 AS build
ARG AGENTFORGE_API_ORIGIN=http://api:8000
ENV AGENTFORGE_API_ORIGIN=$AGENTFORGE_API_ORIGIN
ENV NEXT_TELEMETRY_DISABLED=1
WORKDIR /srv/agentforge
COPY package.json package-lock.json ./
COPY apps/web/package.json apps/web/package.json
COPY packages/api-client/package.json packages/api-client/package.json
RUN npm ci --ignore-scripts
COPY apps/web apps/web
COPY packages/api-client packages/api-client
RUN npm run build

FROM node:24.16.0-bookworm-slim@sha256:2c87ef9bd3c6a3bd4b472b4bec2ce9d16354b0c574f736c476489d09f560a203
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 HOSTNAME=0.0.0.0 PORT=3000
WORKDIR /srv/agentforge
COPY --from=build --chown=node:node /srv/agentforge/apps/web/.next/standalone ./
COPY --from=build --chown=node:node /srv/agentforge/apps/web/.next/static ./apps/web/.next/static
USER node
EXPOSE 3000
CMD ["node", "apps/web/server.js"]
