import type { APIRoute } from 'astro';
import { countStars } from '../lib/stars';

// The number of the build. On berd.cloud public/_worker.js answers here with
// the number of the last minute, and with this one when it gets none.
export const GET: APIRoute = async () => Response.json({ stars: await countStars() });
