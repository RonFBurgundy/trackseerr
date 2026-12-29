import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { sizedArtUrl, tileArtSources } from './artSrc';

describe('sizedArtUrl', () => {
  it('appends ?size= to a local path', () => {
    assert.equal(sizedArtUrl('/api/art/album/1', 250), '/api/art/album/1?size=250');
  });

  it('appends &size= when a query string is already present', () => {
    assert.equal(sizedArtUrl('/api/art/album/1?v=2', 64), '/api/art/album/1?v=2&size=64');
  });

  it('preserves the URL hash fragment', () => {
    assert.equal(sizedArtUrl('/api/art/album/1?v=2#frag', 500), '/api/art/album/1?v=2&size=500#frag');
    assert.equal(sizedArtUrl('/api/art/album/1#frag', 64), '/api/art/album/1?size=64#frag');
  });

  it('leaves https:// URLs unchanged', () => {
    const remote = 'https://coverartarchive.org/release/123/front.jpg';
    assert.equal(sizedArtUrl(remote, 250), remote);
  });

  it('leaves protocol-relative //cdn URLs unchanged', () => {
    const cdn = '//cdn-images.dzcdn.net/images/cover/abc/500x500.jpg';
    assert.equal(sizedArtUrl(cdn, 250), cdn);
  });
});

describe('tileArtSources', () => {
  it('builds 250px src and 500px 2x srcSet for local paths', () => {
    assert.deepEqual(tileArtSources('/api/art/artist/42'), {
      src: '/api/art/artist/42?size=250',
      srcSet: '/api/art/artist/42?size=500 2x',
    });
  });

  it('returns empty srcSet for remote URLs', () => {
    const remote = 'https://coverartarchive.org/release/123/front.jpg';
    assert.deepEqual(tileArtSources(remote), { src: remote, srcSet: '' });
  });

  it('returns empty srcSet for protocol-relative URLs', () => {
    const cdn = '//cdn-images.dzcdn.net/images/cover/abc/500x500.jpg';
    assert.deepEqual(tileArtSources(cdn), { src: cdn, srcSet: '' });
  });
});
