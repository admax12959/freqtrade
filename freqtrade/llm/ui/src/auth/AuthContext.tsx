import React, { createContext, useCallback, useContext, useEffect, useState } from 'react';
import {
  clearStoredSession,
  getStoredSession,
  loginWithBasicAuth,
  setUnauthorizedHandler,
} from '../api/client';

interface AuthContextValue {
  isAuthenticated: boolean;
  username: string | null;
  login: (username: string, password: string) => Promise<void>;
  logout: () => void;
}

const AuthContext = createContext<AuthContextValue | undefined>(undefined);

export const AuthProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const initial = getStoredSession();
  const [isAuthenticated, setIsAuthenticated] = useState<boolean>(Boolean(initial.accessToken));
  const [username, setUsername] = useState<string | null>(initial.username);

  const logout = useCallback(() => {
    clearStoredSession();
    setIsAuthenticated(false);
    setUsername(null);
  }, []);

  useEffect(() => {
    setUnauthorizedHandler(() => {
      setIsAuthenticated(false);
      setUsername(null);
    });
    return () => {
      setUnauthorizedHandler(null);
    };
  }, []);

  const login = useCallback(async (user: string, password: string) => {
    const res = await loginWithBasicAuth(user, password);
    setIsAuthenticated(true);
    setUsername(res.username);
  }, []);

  return (
    <AuthContext.Provider value={{ isAuthenticated, username, login, logout }}>
      {children}
    </AuthContext.Provider>
  );
};

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error('useAuth 必须在 AuthProvider 内使用');
  }
  return ctx;
}
