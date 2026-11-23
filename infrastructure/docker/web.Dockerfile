FROM node:24.16.0-bookworm-slim AS build
ENV NEXT_TELEMETRY_DISABLED=1
WORKDIR /srv/agentforge
COPY package.json package-lock.json ./
COPY apps/web/package.json apps/web/package.json
COPY packages/api-client/package.json packages/api-client/package.json
RUN npm ci --ignore-scripts
COPY apps/web apps/web
COPY packages/api-client packages/api-client
RUN npm run build

FROM node:24.16.0-bookworm-slim
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1
WORKDIR /srv/agentforge
COPY --from=build --chown=node:node /srv/agentforge /srv/agentforge
USER node
EXPOSE 3000
CMD ["npm", "run", "start", "--workspace", "@agentforge/web"]
