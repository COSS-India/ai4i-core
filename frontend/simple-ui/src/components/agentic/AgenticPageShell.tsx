import { Center } from "@chakra-ui/react";
import Head from "next/head";
import React from "react";
import ContentLayout from "../common/ContentLayout";
import LoadingSpinner from "../common/LoadingSpinner";
import { getPlatformName } from "../../config/runtimeConfig";
import { useAuth } from "../../hooks/useAuth";

type AgenticPageShellProps = {
  title: string;
  description: string;
  fillHeight?: boolean;
  children: React.ReactNode;
};

/**
 * Head + content card for the Agents and Tools pages. AuthGuard owns the
 * sign-in redirect and the role check for these routes.
 */
export default function AgenticPageShell({
  title,
  description,
  fillHeight = false,
  children,
}: Readonly<AgenticPageShellProps>) {
  const { isAuthenticated, isLoading } = useAuth();

  if (isLoading || !isAuthenticated) {
    return (
      <ContentLayout>
        <Center h="400px">
          <LoadingSpinner size="xl" />
        </Center>
      </ContentLayout>
    );
  }

  return (
    <>
      <Head>
        <title>{`${title} - ${getPlatformName()}`}</title>
        <meta name="description" content={description} />
      </Head>
      <ContentLayout fillHeight={fillHeight}>{children}</ContentLayout>
    </>
  );
}
