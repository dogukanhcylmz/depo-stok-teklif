# Ekran: iki aşamalı imaj.
# 1) node ile derlenir (sürümler package-lock.json'dan, npm ci ile birebir).
# 2) Yalnızca derlenmiş statik dosyalar nginx'e kopyalanır; node imajda kalmaz.
FROM node:22.12-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
RUN npm run build

# nginx >= 1.27.3: upstream "resolve" desteği (nginx.conf).
FROM nginx:1.27.5-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
