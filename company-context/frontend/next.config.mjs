const dev = process.env.NODE_ENV === 'development';
export default {
  ...(!dev ? { output: 'export' } : {}),
  ...(dev ? { async rewrites() { return ['/auth/:path*', '/v1/:path*'].map(source => ({source, destination: `http://127.0.0.1:8010${source}`})); } } : {}),
};
