'use client';

import { useSyncExternalStore } from 'react';
import { getSession, getToken } from './api';

const subscribe = () => () => {};

/** Read the stored login without hydration mismatches (server renders as not hydrated). */
export function useSession() {
  const hydrated = useSyncExternalStore(
    subscribe,
    () => true,
    () => false,
  );
  const token = useSyncExternalStore(
    subscribe,
    () => getToken() ?? '',
    () => '',
  );
  const raw = useSyncExternalStore(
    subscribe,
    () => JSON.stringify(getSession()),
    () => 'null',
  );
  const session = JSON.parse(raw) as ReturnType<typeof getSession>;
  return { hydrated, token, session, isAdmin: session?.role === 'ADMIN' };
}
