import React, { createContext, useContext, useState, useEffect } from 'react';
import { authApi, setApiAuthState } from '../services/api';

export const AUTH_STATES = {
    AUTHENTICATED: 'AUTHENTICATED',
    UNAUTHENTICATED: 'UNAUTHENTICATED',
    VERIFYING: 'VERIFYING',
    TEMPORARILY_UNAVAILABLE: 'TEMPORARILY_UNAVAILABLE',
};

const AuthContext = createContext(undefined);

export const AuthProvider = ({ children }) => {
    const [user, setUser] = useState(null);
    const [token, setToken] = useState(localStorage.getItem('token'));
    const [authState, setAuthState] = useState(
        token ? AUTH_STATES.VERIFYING : AUTH_STATES.UNAUTHENTICATED
    );
    const [isLoading, setIsLoading] = useState(Boolean(token));
    const [lastError, setLastError] = useState(null);

    const handleUnauthenticated = () => {
        localStorage.removeItem('token');
        localStorage.removeItem('user');
        setToken(null);
        setUser(null);
        setAuthState(AUTH_STATES.UNAUTHENTICATED);
    };

    const fetchCurrentUser = async () => {
        const storedToken = localStorage.getItem('token') || token;
        if (!storedToken) {
            setUser(null);
            setAuthState(AUTH_STATES.UNAUTHENTICATED);
            setIsLoading(false);
            return;
        }

        setAuthState(AUTH_STATES.VERIFYING);
        setIsLoading(true);
        setLastError(null);

        try {
            const res = await authApi.getMe();
            if (res.success && res.data) {
                setUser(res.data);
                setAuthState(AUTH_STATES.AUTHENTICATED);
            } else {
                handleUnauthenticated();
            }
        } catch (err) {
            const status = err.status || err.response?.status;
            setLastError(err);

            if (status === 401) {
                // Token expired, revoked, or missing/invalid tv claim (BUG-073)
                handleUnauthenticated();
            } else if (status === 403) {
                // BUG-074: 403 Forbidden is a permission check, not session expiration
                // Do NOT logout user; maintain authenticated state for valid session
                setAuthState(AUTH_STATES.AUTHENTICATED);
            } else {
                // BUG-074: 5xx, network error, timeout -> preserve token and mark TEMPORARILY_UNAVAILABLE
                setAuthState(AUTH_STATES.TEMPORARILY_UNAVAILABLE);
            }
        } finally {
            setIsLoading(false);
        }
    };

    useEffect(() => {
        if (token) {
            fetchCurrentUser();
        } else {
            setAuthState(AUTH_STATES.UNAUTHENTICATED);
            setIsLoading(false);
        }
    }, [token]);

    // Synchronize API client privileged-write gate with current authState
    useEffect(() => {
        setApiAuthState(authState);
    }, [authState]);

    // Global listener for 401 events dispatched by api interceptor
    useEffect(() => {
        const handleUnauthorizedEvent = () => {
            handleUnauthenticated();
        };
        if (typeof window !== 'undefined') {
            window.addEventListener('auth:unauthorized', handleUnauthorizedEvent);
            return () => window.removeEventListener('auth:unauthorized', handleUnauthorizedEvent);
        }
    }, []);

    const login = async (username, password) => {
        const res = await authApi.login(username, password);
        if (res.success && res.data) {
            const { access_token, user_id, username: uName, full_name, role, avatar_url } = res.data;
            localStorage.setItem('token', access_token);
            sessionStorage.setItem('just_logged_in', 'true');
            sessionStorage.removeItem('just_logged_out');
            setToken(access_token);
            setUser({
                id: user_id,
                username: uName,
                email: `${uName}@center.edu.vn`,
                full_name,
                role,
                avatar_url: avatar_url || null,
                is_active: true,
            });
            setAuthState(AUTH_STATES.AUTHENTICATED);
            try {
                const url = new URL(window.location.href);
                url.searchParams.set('tab', 'dashboard');
                window.history.replaceState({ tab: 'dashboard' }, '', url.toString());
            } catch (e) {
                // ignore
            }
        }
        return res;
    };

    const register = async (userData) => {
        const res = await authApi.register(userData);
        if (res.success && res.data) {
            const { access_token, user_id, username: uName, full_name, role, avatar_url } = res.data;
            localStorage.setItem('token', access_token);
            sessionStorage.setItem('just_logged_in', 'true');
            sessionStorage.removeItem('just_logged_out');
            setToken(access_token);
            setUser({
                id: user_id,
                username: uName,
                email: userData.email,
                full_name,
                role,
                avatar_url: avatar_url || null,
                is_active: true,
            });
            setAuthState(AUTH_STATES.AUTHENTICATED);
            try {
                const url = new URL(window.location.href);
                url.searchParams.set('tab', 'dashboard');
                window.history.replaceState({ tab: 'dashboard' }, '', url.toString());
            } catch (e) {
                // ignore
            }
        }
        return res;
    };

    const updateUserProfile = (updatedFields) => {
        setUser((prev) => (prev ? { ...prev, ...updatedFields } : prev));
    };

    const refreshUser = async () => {
        await fetchCurrentUser();
    };

    // Logout flow adhering to D-01 & Section 7.5:
    // When token exists, call server endpoint to increment token_version across all devices.
    const logout = async () => {
        const currentToken = localStorage.getItem('token') || token;
        let serverRevoked = false;

        if (currentToken) {
            try {
                await authApi.logout();
                serverRevoked = true;
            } catch (e) {
                // Server unavailable or network error: log warning, but do NOT block user local logout
                console.warn('Server logout unreachable or failed. Revocation unconfirmed on server.', e);
                serverRevoked = false;
            }
        }

        // Clean local session state
        localStorage.removeItem('token');
        sessionStorage.setItem('just_logged_out', 'true');
        sessionStorage.removeItem('just_logged_in');
        setToken(null);
        setUser(null);
        setAuthState(AUTH_STATES.UNAUTHENTICATED);

        try {
            const url = new URL(window.location.href);
            url.searchParams.delete('tab');
            window.history.replaceState({}, '', url.pathname);
        } catch (e) {
            // ignore
        }

        return { success: true, serverRevoked };
    };

    const hasRole = (roles) => {
        if (!user || authState !== AUTH_STATES.AUTHENTICATED) return false;
        return roles.includes(user.role);
    };

    return (
        <AuthContext.Provider
            value={{
                user,
                token,
                authState,
                isAuthenticated: authState === AUTH_STATES.AUTHENTICATED,
                isVerifying: authState === AUTH_STATES.VERIFYING,
                isUnavailable: authState === AUTH_STATES.TEMPORARILY_UNAVAILABLE,
                isLoading: authState === AUTH_STATES.VERIFYING || isLoading,
                lastError,
                retryAuth: fetchCurrentUser,
                login,
                register,
                updateUserProfile,
                refreshUser,
                logout,
                hasRole,
            }}
        >
            {children}
        </AuthContext.Provider>
    );
};

export const useAuth = () => {
    const context = useContext(AuthContext);
    if (!context) {
        throw new Error('useAuth must be used within an AuthProvider');
    }
    return context;
};
