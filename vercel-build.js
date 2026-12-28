// Vercel'de çalışır: sayfadaki "Programı indir" bağlantısını bu deponun son sürümüne (Release) yönlendirir.
const fs = require('fs');

const { VERCEL_GIT_REPO_OWNER: owner, VERCEL_GIT_REPO_SLUG: repo, PROGRAM_URL } = process.env;
const download = PROGRAM_URL || (owner && repo ? `https://github.com/${owner}/${repo}/releases/latest/download/CS2-Fragmovie-Kur.exe` : null);
fs.writeFileSync('fragmovie/static/site.json', JSON.stringify({ download }));
console.log('Program adresi:', download || 'bilinmiyor (PROGRAM_URL ortam değişkenini ayarla)');
