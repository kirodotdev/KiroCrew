// Configuration of @hey-api/openapi-ts for the TypeScript client.
// regenerate.sh sets CREW_SDK_SPEC and CREW_SDK_TS_OUT.
export default {
  input: process.env.CREW_SDK_SPEC,
  output: {
    path: process.env.CREW_SDK_TS_OUT,
    // The package ships as ES modules for Node, which needs the extension.
    module: { extension: '.js' },
  },
  plugins: ['@hey-api/client-fetch', '@hey-api/typescript', '@hey-api/sdk'],
};
