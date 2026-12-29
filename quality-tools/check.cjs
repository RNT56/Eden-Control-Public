// Resolve tooling outside the disposable source copy. No project configuration is executed.
const { createRequire } = require('node:module');
const path = require('node:path');
const tools = createRequire(path.resolve(process.argv[2] || __dirname, 'package.json'));
const { ESLint } = tools('eslint');
const globals = tools('globals');
const pins = require('./package.json').devDependencies;

async function run() {
  if (ESLint.version !== pins.eslint) throw Error('Install the pinned quality tools');
  const checker = new ESLint({
    overrideConfigFile: true,
    overrideConfig: [
      { ignores: ['console/static/three.module.js', 'console/static/RoundedBoxGeometry.js'] },
      {
        languageOptions: { globals: globals.browser },
        rules: {
          'no-undef': 'error',
          'no-unused-vars': ['error', { args: 'none', caughtErrors: 'none' }],
          'no-dupe-keys': 'error',
          'no-unreachable': 'error',
          'no-fallthrough': 'error',
          'no-duplicate-imports': 'error',
        },
      },
    ],
  });
  const results = await checker.lintFiles(['console/static/*.js']);
  if (results.some((r) => r.errorCount)) {
    console.error((await checker.loadFormatter('stylish')).format(results));
    process.exitCode = 1;
  }
}
run().catch((err) => {
  console.error(err.message);
  process.exitCode = 1;
});
