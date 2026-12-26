/**
 * Login form component with Chakra UI
 */
import { ViewIcon, ViewOffIcon } from "@chakra-ui/icons";
import {
  Alert,
  AlertDescription,
  AlertIcon,
  AlertTitle,
  Box,
  CloseButton,
  Button,
  Checkbox,
  FormControl,
  FormLabel,
  Heading,
  IconButton,
  Input,
  InputGroup,
  InputRightElement,
  Link,
  Text,
  Tooltip,
  VStack,
} from "@chakra-ui/react";
import NextLink from "next/link";
import React, { useState } from "react";
import { useAuth } from "../../hooks/useAuth";
import { LoginRequest } from "../../types/auth";
import LoadingSpinner from "../common/LoadingSpinner";
import { getApiBaseUrl } from "../../services/api";
import { apiEndpoints } from "../../services/apiEndpoints";

interface LoginFormProps {
  onSuccess?: () => void;
  onSwitchToRegister?: () => void;
  bannerMessage?: string | null;
  onDismissBanner?: () => void;
}

const LoginForm: React.FC<LoginFormProps> = ({
  onSuccess,
  onSwitchToRegister,
  bannerMessage = null,
  onDismissBanner,
}) => {
  const { login, guestLogin, isLoading, isLoginLoading, isGuestLoginLoading, error, clearError } = useAuth();
  const [formData, setFormData] = useState<LoginRequest>({
    email: "",
    password: "",
    remember_me: false,
  });
  const [showPassword, setShowPassword] = useState(false);
  const [loginAttempted, setLoginAttempted] = useState(false);
  const [loginError, setLoginError] = useState<string | null>(null);

  // Clear any initialization errors when component mounts
  React.useEffect(() => {
    clearError();
    setLoginAttempted(false);
    setLoginError(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const extractLoginErrorMessage = (err: unknown): string => {
    if (typeof err === 'string') return err;
    if (err instanceof Error && err.message) return err.message;
    if (err && typeof err === 'object') {
      const errorObj = err as {
        message?: string;
        detail?: string;
        error?: string;
        response?: { data?: { detail?: string | { message?: string }; message?: string } };
      };
      const detail = errorObj.response?.data?.detail;
      const detailMessage =
        typeof detail === 'object' && detail !== null && detail.message != null
          ? String(detail.message)
          : detail != null
            ? String(detail)
            : undefined;
      return (
        errorObj.message ||
        detailMessage ||
        errorObj.detail ||
        errorObj.error ||
        errorObj.response?.data?.message ||
        'Login failed'
      );
    }
    return 'Login failed';
  };

  // Sync hook error into local state after a login attempt (kept if global error is cleared elsewhere)
  React.useEffect(() => {
    if (!loginAttempted || !error || error === 'Failed to initialize authentication') {
      return;
    }
    setLoginError(extractLoginErrorMessage(error));
  }, [error, loginAttempted]);

  const dismissLoginError = () => {
    setLoginError(null);
    clearError();
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    onDismissBanner?.();
    clearError();
    setLoginError(null);
    setLoginAttempted(true);

    try {
      await login(formData);
      // Login successful - close modal immediately via onSuccess callback
      // This ensures the modal closes as soon as /me endpoint succeeds
      console.log(
        "LoginForm: Login successful, calling onSuccess to close modal"
      );
      onSuccess?.();
      setLoginAttempted(false);
      setLoginError(null);
    } catch (err) {
      console.error("LoginForm: Login failed with error:", err);
      setLoginError(extractLoginErrorMessage(err));
    }
  };

  const handleGuestSignIn = async () => {
    onDismissBanner?.();
    clearError();
    setLoginError(null);
    setLoginAttempted(true);

    try {
      await guestLogin();
      onSuccess?.();
      setLoginAttempted(false);
      setLoginError(null);
    } catch (err) {
      console.error("LoginForm: Guest login failed with error:", err);
      setLoginError(extractLoginErrorMessage(err));
    }
  };

  const handleChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const { name, value, type, checked } = e.target;
    setFormData((prev) => ({
      ...prev,
      [name]: type === "checkbox" ? checked : value,
    }));
  };

  return (
    <Box maxW="md" mx="auto" p={6}>
      <Heading size="lg" textAlign="center" mb={6} color="neutral.800">
        Sign In
      </Heading>

      <form onSubmit={handleSubmit}>
        <VStack spacing={4}>
          {bannerMessage && (
            <Alert status="success" borderRadius="md" width="full">
              <AlertIcon />
              <Box flex="1">
                <AlertDescription fontSize="sm" display="block">
                  {bannerMessage}
                </AlertDescription>
              </Box>
            </Alert>
          )}

          {loginError && (
            <Alert status="error" borderRadius="md" width="full">
              <AlertIcon />
              <Box flex="1">
                <AlertTitle fontSize="sm">Login Failed</AlertTitle>
                <AlertDescription fontSize="sm" display="block">
                  {loginError}
                </AlertDescription>
              </Box>
              <CloseButton
                alignSelf="flex-start"
                position="relative"
                right={-1}
                top={-1}
                onClick={dismissLoginError}
                aria-label="Dismiss login error"
              />
            </Alert>
          )}

          <FormControl isRequired>
            <FormLabel>Email</FormLabel>
            <Input
              type="email"
              name="email"
              value={formData.email}
              onChange={handleChange}
              placeholder="Enter your email"
              size="md"
            />
          </FormControl>

          <FormControl isRequired>
            <FormLabel>Password</FormLabel>
            <InputGroup>
              <Input
                type={showPassword ? "text" : "password"}
                name="password"
                value={formData.password}
                onChange={handleChange}
                placeholder="Enter your password"
                size="md"
                pr="4.5rem"
              />
              <InputRightElement width="4.5rem">
                <IconButton
                  aria-label={showPassword ? "Hide password" : "Show password"}
                  icon={showPassword ? <ViewIcon /> : <ViewOffIcon />}
                  h="1.75rem"
                  size="sm"
                  onClick={() => setShowPassword(!showPassword)}
                  variant="ghost"
                />
              </InputRightElement>
            </InputGroup>
          </FormControl>

          {/* Forgot Password — navigates to /auth/forgot-password (per security spec) */}
          <Box textAlign="right" mt={-2}>
            <NextLink href="/auth/forgot-password" passHref legacyBehavior>
              <Link fontSize="sm">
                Forgot Password?
              </Link>
            </NextLink>
          </Box>

          <FormControl>

              <Checkbox
                name="remember_me"
                checked={formData.remember_me}
                onChange={handleChange}
              >
                Remember me
              </Checkbox>
          </FormControl>

          <Button
            type="submit"
            size="md"
            width="full"
            bg="blue.500"
            color="white"
            _hover={{ bg: "blue.600", _disabled: { bg: "blue.500" } }}
            _active={{ bg: "blue.700" }}
            isLoading={isLoginLoading}
            loadingText="Signing in..."
            disabled={isLoading}
          >
            {isLoginLoading ? <LoadingSpinner size="sm" /> : "Sign In"}
          </Button>

          <Button
            type="button"
            variant="outline"
            colorScheme="teal"
            size="md"
            width="full"
            isLoading={isGuestLoginLoading}
            loadingText="Signing in as guest..."
            disabled={isLoading}
            onClick={handleGuestSignIn}
          >
            Sign in as Guest
          </Button>

          <Box width="full" py={2}>
            <Text
              fontSize="sm"
              color="neutral.500"
              textAlign="center"
              position="relative"
              _before={{
                content: '""',
                position: "absolute",
                left: 0,
                top: "50%",
                width: "40%",
                height: "1px",
                bg: "neutral.300",
              }}
              _after={{
                content: '""',
                position: "absolute",
                right: 0,
                top: "50%",
                width: "40%",
                height: "1px",
                bg: "neutral.300",
              }}
            >
              OR
            </Text>
          </Box>

          <Button
            type="button"
            bg="orange.300"
            color="neutral.800"
            _dark={{ color: "gray.800" }} // dark text on the light orange in both modes
            size="md"
            width="full"
            _hover={{ bg: "orange.400" }}
            _active={{ bg: "orange.500" }}
            onClick={() => {
              const apiBaseUrl =
                getApiBaseUrl() || (typeof window !== "undefined"
                  ? window.location.origin
                  : "");
              const frontendCallback =
                typeof window !== "undefined"
                  ? `${window.location.origin}/auth/callback`
                  : "http://localhost:3000/auth/callback";
              const redirect = encodeURIComponent(frontendCallback);
              window.location.href = `${apiBaseUrl}${apiEndpoints.auth.oauthGoogleAuthorize}?redirect_uri=${redirect}`;
            }}
            leftIcon={
              <svg width="18" height="18" viewBox="0 0 18 18" xmlns="http://www.w3.org/2000/svg">
                <g fill="#000" fillRule="evenodd">
                  <path
                    d="M17.64 9.2045c0-.6381-.0573-1.2518-.1636-1.8409H9v3.4814h4.8436c-.2086 1.125-.8427 2.0782-1.7955 2.7164v2.2581h2.9087c1.7023-1.5668 2.6832-3.874 2.6832-6.615z"
                    fill="#4285F4"
                  />
                  <path
                    d="M9 18c2.43 0 4.4673-.806 5.9564-2.1805l-2.9087-2.2581c-.8059.54-1.8368.859-3.0477.859-2.344 0-4.3282-1.5831-5.036-3.7104H.9574v2.3318C2.4382 15.9832 5.4818 18 9 18z"
                    fill="#34A853"
                  />
                  <path
                    d="M3.964 10.71c-.18-.54-.2822-1.1168-.2822-1.71s.1023-1.17.2823-1.71V4.9582H.9573C.3477 6.1732 0 7.5477 0 9s.3477 2.8268.9573 4.0418L3.964 10.71z"
                    fill="#FBBC05"
                  />
                  <path
                    d="M9 3.5795c1.3214 0 2.5077.4541 3.4405 1.3459l2.5813-2.5814C13.4632.8918 11.426 0 9 0 5.4818 0 2.4382 2.0168.9574 4.9582L3.964 7.29C4.6718 5.1627 6.6559 3.5795 9 3.5795z"
                    fill="#EA4335"
                  />
                </g>
              </svg>
            }
          >
            Sign in with Google
          </Button>
        </VStack>
      </form>

      <Box mt={6} textAlign="center">
        <Text fontSize="sm" color="neutral.600">
          Don&apos;t have an account?{" "}
          <Link
            fontWeight="medium"
            onClick={onSwitchToRegister}
            _hover={{ textDecoration: "underline" }}
            cursor="pointer"
          >
            Sign up
          </Link>
        </Text>
      </Box>
    </Box>
  );
};

export default LoginForm;
