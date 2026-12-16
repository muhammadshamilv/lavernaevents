import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { getInvitationByToken, setContactOptOut, submitGuestResponse } from "@/api/responses.api";
import type { InvitationPublicDetails, SubmitResponsePayload } from "@/types/response.types";

export const responseKeys = {
  all: ["invitation-response"] as const,
  detail: (token: string) => ["invitation-response", token] as const,
};

export function useInvitationByToken(responseToken: string | undefined) {
  return useQuery({
    queryKey: responseKeys.detail(responseToken ?? ""),
    queryFn: () => getInvitationByToken(responseToken as string),
    enabled: !!responseToken,
    // A guessed/invalid token 404s forever - retrying it just delays
    // showing the "invalid link" state to the guest.
    retry: false,
  });
}

export function useSubmitGuestResponse(responseToken: string | undefined) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: (payload: SubmitResponsePayload) =>
      submitGuestResponse(responseToken as string, payload),
    onSuccess: () => {
      if (responseToken) {
        queryClient.invalidateQueries({ queryKey: responseKeys.detail(responseToken) });
      }
    },
  });
}

export function useContactOptOut(responseToken: string | undefined) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: (optOut: boolean) => setContactOptOut(responseToken as string, optOut),
    onSuccess: (result) => {
      if (!responseToken) return;
      // Update the page straight away, then refetch to stay in step.
      queryClient.setQueryData(
        responseKeys.detail(responseToken),
        (previous: InvitationPublicDetails | undefined) =>
          previous ? { ...previous, contact_opted_out: result.contact_opted_out } : previous
      );
      queryClient.invalidateQueries({ queryKey: responseKeys.detail(responseToken) });
    },
  });
}
